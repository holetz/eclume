//! Sample ring buffer between the audio callback (producer, real time) and the recorder (consumer).
//!
//! Idea adapted from fastrepl/anarlog@bfb8d9e4ff7fcc8c9aeab2f52cc020d16b195e43:
//! crates/audio-actual/src/rt_ring.rs
//! (MIT; see VENDOR.md), rewritten without async wakers: the consumer reads with a timeout.
//!
//! A full ring drops samples. The writer counts them and where the gap opened; the reader puts
//! silence of the same length there, so the track keeps its length and its place beside the others.
//! Contract: docs/standards/code/desktop-gravacao.md §Sources.

use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicU64, Ordering};
use std::time::{Duration, Instant};

use ringbuf::traits::{Consumer, Observer, Producer, Split};
use ringbuf::{HeapCons, HeapProd, HeapRb};

use crate::AudioSource;

/// How long the consumer may stall without losing audio. The longest stall measured was 13.5 s, on
/// a machine starved of CPU, memory and disk (holetz/eclume spec 821).
pub const HOLD_SECONDS: usize = 60;
/// Lowest rate the capacity is computed for: some backends only learn the rate after opening.
const MIN_CAPACITY_RATE: u32 = 48_000;

const POLL_INTERVAL: Duration = Duration::from_millis(5);

/// Ring capacity, in samples, holding [`HOLD_SECONDS`] of a source at `sample_rate`.
pub fn capacity_for(sample_rate: u32) -> usize {
    sample_rate.max(MIN_CAPACITY_RATE) as usize * HOLD_SECONDS
}

struct Shared {
    alive: AtomicBool,
    /// Another ring took over: the writer takes nothing more.
    cut: AtomicBool,
    sample_rate: AtomicU32,
    /// Samples dropped since startup.
    dropped: AtomicU64,
    /// Where the last gap opened: how many samples had entered the ring before it.
    gap_at: AtomicU64,
}

/// Creates a connected ring: [`RingWriter`] goes to the callback, [`RingSource`] to the recorder.
pub fn channel(capacity: usize, sample_rate: u32) -> (RingWriter, RingSource) {
    let mut ring = HeapRb::<f32>::new(capacity);
    // Touches every page now, so the callback never waits for the first use of one.
    ring.push_iter(std::iter::repeat(0.0));
    ring.clear();
    let (producer, consumer) = ring.split();
    let shared = Arc::new(Shared {
        alive: AtomicBool::new(true),
        cut: AtomicBool::new(false),
        sample_rate: AtomicU32::new(sample_rate),
        dropped: AtomicU64::new(0),
        gap_at: AtomicU64::new(0),
    });
    (
        RingWriter {
            producer,
            shared: Arc::clone(&shared),
            written: 0,
            in_gap: false,
        },
        RingSource {
            consumer,
            shared,
            taken: 0,
            silenced: 0,
            stop: None,
        },
    )
}

/// Producer side. Does not allocate, lock or log: safe to use in the real-time callback.
pub struct RingWriter {
    producer: HeapProd<f32>,
    shared: Arc<Shared>,
    /// Samples that entered the ring.
    written: u64,
    /// The last sample was dropped.
    in_gap: bool,
}

impl RingWriter {
    /// Pushes `frames` interleaved frames of `channels` channels, downmixing by averaging.
    /// `sample(i)` returns the sample at interleaved index `i`, already in `f32`.
    pub fn push_interleaved(
        &mut self,
        frames: usize,
        channels: usize,
        mut sample: impl FnMut(usize) -> f32,
    ) {
        if channels == 0 {
            return;
        }
        for frame in 0..frames {
            let base = frame * channels;
            let mut sum = 0.0f32;
            for channel in 0..channels {
                sum += sample(base + channel);
            }
            self.push(sum / channels as f32);
        }
    }

    /// Counts a dropped sample at once, before any later one enters the ring: whoever reads the
    /// sample after a gap already sees the gap.
    fn push(&mut self, sample: f32) {
        if self.shared.cut.load(Ordering::Acquire) {
            return;
        }
        if self.producer.try_push(sample).is_ok() {
            self.written += 1;
            self.in_gap = false;
            return;
        }
        if !self.in_gap {
            self.in_gap = true;
            self.shared.gap_at.store(self.written, Ordering::Relaxed);
        }
        self.shared.dropped.fetch_add(1, Ordering::Release);
    }

    /// Pushes interleaved little-endian `f32` bytes.
    pub fn push_f32le_bytes(&mut self, bytes: &[u8], channels: usize) {
        if channels == 0 {
            return;
        }
        let frames = bytes.len() / (channels * 4);
        self.push_interleaved(frames, channels, |i| {
            let at = i * 4;
            f32::from_le_bytes([bytes[at], bytes[at + 1], bytes[at + 2], bytes[at + 3]])
        });
    }

    pub fn set_sample_rate(&self, rate: u32) {
        if rate > 0 {
            self.shared.sample_rate.store(rate, Ordering::Release);
        }
    }

    /// Marks the source as closed; the consumer receives `None` after draining the ring.
    pub fn close(&self) {
        self.shared.alive.store(false, Ordering::Release);
    }

    /// A handle that can only close the source, for error callbacks separate from the producer.
    pub fn closer(&self) -> RingCloser {
        RingCloser(Arc::clone(&self.shared))
    }
}

/// Closes the source from another context (error callback, control thread).
#[derive(Clone)]
pub struct RingCloser(Arc<Shared>);

impl RingCloser {
    pub fn close(&self) {
        self.0.alive.store(false, Ordering::Release);
    }
}

/// Stops a ring from taking samples, without ending it: what it holds, gap included, stays to be
/// read. What arrives afterwards is neither kept nor counted as lost.
#[derive(Clone)]
pub struct RingCutter(Arc<Shared>);

impl RingCutter {
    pub fn cut(&self) {
        self.0.cut.store(true, Ordering::Release);
    }
}

/// Consumer side. On drop, runs the registered `stop`, which shuts down the backend.
pub struct RingSource {
    consumer: HeapCons<f32>,
    shared: Arc<Shared>,
    /// Samples that left the ring.
    taken: u64,
    /// Dropped samples already returned as silence.
    silenced: u64,
    stop: Option<Box<dyn FnOnce() + Send>>,
}

impl RingSource {
    /// Registers what shuts down the backend (capture thread signal, join, etc.).
    pub fn on_stop(mut self, stop: impl FnOnce() + Send + 'static) -> Self {
        self.stop = Some(Box::new(stop));
        self
    }

    /// A handle that cuts the ring from another thread.
    pub fn cutter(&self) -> RingCutter {
        RingCutter(Arc::clone(&self.shared))
    }

    /// Puts the silence of a gap in `out`, whose first sample is the ring's `first`-th. A gap past
    /// `out` waits for the read that reaches it.
    fn fill_gap(&mut self, out: &mut Vec<f32>, first: u64) {
        let dropped = self.shared.dropped.load(Ordering::Acquire);
        let gap_at = self.shared.gap_at.load(Ordering::Relaxed);
        if dropped == self.silenced || gap_at > self.taken {
            return;
        }
        let missing = usize::try_from(dropped - self.silenced).unwrap_or(0);
        let at = usize::try_from(gap_at.saturating_sub(first)).unwrap_or(0);
        out.splice(at..at, std::iter::repeat_n(0.0, missing));
        self.silenced = dropped;
    }
}

impl AudioSource for RingSource {
    fn sample_rate(&self) -> u32 {
        self.shared.sample_rate.load(Ordering::Acquire)
    }

    /// Samples dropped because the ring buffer was full since startup.
    fn dropped_samples(&self) -> u64 {
        self.shared.dropped.load(Ordering::Relaxed)
    }

    fn read(&mut self, timeout: Duration) -> Option<Vec<f32>> {
        let deadline = Instant::now() + timeout;
        loop {
            let mut out = vec![0.0f32; self.consumer.occupied_len()];
            let popped = self.consumer.pop_slice(&mut out);
            out.truncate(popped);
            let first = self.taken;
            self.taken += popped as u64;
            self.fill_gap(&mut out, first);
            if !out.is_empty() {
                return Some(out);
            }
            if !self.shared.alive.load(Ordering::Acquire) {
                return None;
            }
            let now = Instant::now();
            if now >= deadline {
                return Some(Vec::new());
            }
            std::thread::sleep(POLL_INTERVAL.min(deadline - now));
        }
    }
}

impl Drop for RingSource {
    fn drop(&mut self) {
        self.shared.alive.store(false, Ordering::Release);
        if let Some(stop) = self.stop.take() {
            stop();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn downmix_averages_channels() {
        let (mut writer, mut source) = channel(16, 48_000);
        writer.push_interleaved(2, 2, |i| [1.0, 0.0, -0.5, -0.5][i]);
        assert_eq!(source.read(Duration::ZERO), Some(vec![0.5, -0.5]));
    }

    #[test]
    fn interleaved_f32le_bytes() {
        let (mut writer, mut source) = channel(16, 48_000);
        let bytes: Vec<u8> = [0.25f32, 0.75, 1.0, 0.0]
            .iter()
            .flat_map(|s| s.to_le_bytes())
            .collect();
        writer.push_f32le_bytes(&bytes, 2);
        assert_eq!(source.read(Duration::ZERO), Some(vec![0.5, 0.5]));
    }

    #[test]
    fn timeout_returns_empty_and_closed_source_returns_none() {
        let (writer, mut source) = channel(16, 16_000);
        assert_eq!(source.read(Duration::from_millis(10)), Some(Vec::new()));
        writer.close();
        assert_eq!(source.read(Duration::from_millis(10)), None);
    }

    #[test]
    fn full_ring_counts_dropped_samples_and_rate_changes() {
        let (mut writer, source) = channel(4, 44_100);
        writer.push_interleaved(6, 1, |_| 0.1);
        assert_eq!(source.dropped_samples(), 2);
        writer.set_sample_rate(48_000);
        assert_eq!(source.sample_rate(), 48_000);
    }

    #[test]
    fn default_ring_holds_a_minute_at_any_usual_rate() {
        for rate in [16_000, 44_100, 48_000] {
            let (mut writer, mut source) = channel(capacity_for(rate), rate);
            let minute = rate as usize * HOLD_SECONDS;
            writer.push_interleaved(minute, 1, |_| 0.1);
            assert_eq!(source.dropped_samples(), 0, "{rate} Hz");
            assert_eq!(source.read(Duration::ZERO).unwrap().len(), minute);
        }
    }

    /// Two tracks with the same ring in samples hold different times: each gap has its own place
    /// and length, and the audio after it must land at its true position in both.
    #[test]
    fn gap_becomes_silence_and_later_audio_keeps_its_position() {
        const RING: usize = 30_000;
        for rate in [44_100u32, 48_000] {
            let (mut writer, mut source) = channel(RING, rate);
            // Each sample carries its own position, from 1.
            let mut produced = 0usize;
            let mut deliver = |samples: usize| {
                writer.push_interleaved(samples, 1, |i| (produced + i + 1) as f32);
                produced += samples;
            };
            let mut track = Vec::new();
            for _ in 0..2 {
                // Two seconds without a read, then the reads come back.
                deliver(2 * rate as usize);
                track.extend(source.read(Duration::ZERO).unwrap());
                deliver(rate as usize / 100);
                track.extend(source.read(Duration::ZERO).unwrap());
            }
            assert_eq!(track.len(), 2 * (2 * rate as usize + rate as usize / 100));
            let silent = track.iter().filter(|sample| **sample == 0.0).count();
            assert_eq!(silent as u64, source.dropped_samples());
            assert_eq!(silent, 2 * (2 * rate as usize - RING));
            for (at, sample) in track.iter().enumerate() {
                assert!(
                    *sample == 0.0 || *sample == (at + 1) as f32,
                    "{sample} at {at}, {rate} Hz"
                );
            }
        }
    }

    #[test]
    fn gap_left_open_by_a_closed_source_is_not_lost() {
        let (mut writer, mut source) = channel(4, 16_000);
        writer.push_interleaved(6, 1, |_| 0.5);
        writer.close();
        assert_eq!(
            source.read(Duration::ZERO),
            Some(vec![0.5, 0.5, 0.5, 0.5, 0.0, 0.0])
        );
        assert_eq!(source.read(Duration::ZERO), None);
    }

    #[test]
    fn dropping_source_runs_stop() {
        let flag = Arc::new(AtomicBool::new(false));
        let (_writer, source) = channel(4, 16_000);
        let seen = Arc::clone(&flag);
        drop(source.on_stop(move || seen.store(true, Ordering::Release)));
        assert!(flag.load(Ordering::Acquire));
    }
}
