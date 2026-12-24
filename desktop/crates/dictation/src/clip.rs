//! Capturing one clip: pull the microphone until the person lets go, cancels, or the cap hits.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

use eclume_audio_capture::AudioSource;

use crate::wav;

/// The longest clip: five minutes, 9.6 MB as WAV. The server takes a little more (305 s, 10 MiB).
pub const MAX_CLIP: Duration = Duration::from_secs(300);
/// A clip shorter than this holds no speech worth sending.
pub const MIN_CLIP_MS: u64 = 300;

const POLL: Duration = Duration::from_millis(50);
/// The most reads that follow the one after the stop, while the source says more is queued. A device
/// change queues a few (the silence owed, the old device, the new one); a source that never stops
/// saying so must not hold the clip.
const DRAIN_READS: usize = 8;

/// The quietest level the meter tells from silence, in dBFS.
const FLOOR_DB: f32 = -60.0;

/// Why capture ended.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Ended {
    /// The key was released (or the stop shortcut pressed): deliver the clip.
    Released,
    /// Esc or `--dictate-cancel`: discard the clip.
    Cancelled,
    /// The cap was reached; the clip is delivered as it is.
    MaxDuration,
    /// The microphone vanished.
    SourceEnded,
}

/// The two signals that end a capture, shared with the thread that records.
#[derive(Clone, Debug, Default)]
pub struct Control {
    stop: Arc<AtomicBool>,
    cancel: Arc<AtomicBool>,
}

impl Control {
    pub fn stop(&self) {
        self.stop.store(true, Ordering::SeqCst);
    }

    pub fn cancel(&self) {
        self.cancel.store(true, Ordering::SeqCst);
    }

    pub fn is_cancelled(&self) -> bool {
        self.cancel.load(Ordering::SeqCst)
    }
}

/// A captured clip at [`wav::RATE`].
#[derive(Clone, Debug, PartialEq)]
pub struct Clip {
    pub samples: Vec<f32>,
    pub ended: Ended,
}

impl Clip {
    pub fn duration_ms(&self) -> u64 {
        self.samples.len() as u64 * 1000 / u64::from(wav::RATE)
    }

    /// The clip, ended as [`Ended::Cancelled`] when `control` was cancelled after the capture had
    /// already returned: a late cancel stands, whatever the clip's length.
    pub fn honoring_cancel(mut self, control: &Control) -> Self {
        if control.is_cancelled() {
            self.ended = Ended::Cancelled;
        }
        self
    }

    /// Worth sending: not cancelled, and long enough to hold a word.
    pub fn is_usable(&self) -> bool {
        self.ended != Ended::Cancelled && self.duration_ms() >= MIN_CLIP_MS
    }

    /// The WAV file the server receives.
    pub fn to_wav(&self) -> Vec<u8> {
        wav::encode(&self.samples)
    }
}

/// What one read of the microphone measured, for whoever draws the meter. It carries no audio.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Reading {
    /// RMS of the chunk, from 0 (silence, -60 dBFS or below) to 1 (full scale).
    pub level: f32,
    /// The loudest sample of the chunk, on the same 0..1 scale.
    pub peak: f32,
    /// How much audio the clip holds so far.
    pub captured_ms: u64,
    /// The first chunk with samples: the microphone is really listening from here.
    pub first: bool,
}

/// RMS mapped to 0..1 from [`FLOOR_DB`]..0 dBFS.
pub fn level_of(rms: f32) -> f32 {
    if rms <= 0.0 {
        return 0.0;
    }
    ((20.0 * rms.log10() - FLOOR_DB) / -FLOOR_DB).clamp(0.0, 1.0)
}

/// The level and the peak of `chunk`; both 0 for an empty one.
pub fn measure(chunk: &[f32]) -> (f32, f32) {
    if chunk.is_empty() {
        return (0.0, 0.0);
    }
    let energy = chunk.iter().map(|sample| sample * sample).sum::<f32>() / chunk.len() as f32;
    let peak = chunk
        .iter()
        .fold(0.0_f32, |top, sample| top.max(sample.abs()));
    (level_of(energy.sqrt()), level_of(peak))
}

/// Reads `source` until `control` stops or cancels it, the source ends, or `max` of audio is held;
/// `observer` sees every chunk that was read.
pub fn record(
    source: &mut dyn AudioSource,
    control: &Control,
    max: Duration,
    observer: &mut dyn FnMut(Reading),
) -> Clip {
    let limit = (max.as_secs_f64() * f64::from(wav::RATE)) as usize;
    let mut samples: Vec<f32> = Vec::new();
    let mut drained = 0;
    let ended = loop {
        if control.cancel.load(Ordering::SeqCst) {
            break Ended::Cancelled;
        }
        let stopping = control.stop.load(Ordering::SeqCst);
        match source.read(POLL) {
            None => break Ended::SourceEnded,
            Some(chunk) => {
                let first = samples.is_empty() && !chunk.is_empty();
                samples.extend(wav::resample(&chunk, source.sample_rate(), wav::RATE));
                let (level, peak) = measure(&chunk);
                observer(Reading {
                    level,
                    peak,
                    captured_ms: samples.len() as u64 * 1000 / u64::from(wav::RATE),
                    first,
                });
            }
        }
        if samples.len() >= limit {
            samples.truncate(limit);
            break if stopping {
                Ended::Released
            } else {
                Ended::MaxDuration
            };
        }
        // One more read after the stop signal drains what the device already delivered, and more
        // while the source keeps what follows apart: a device that changed or came back.
        if stopping {
            if drained == DRAIN_READS || !source.has_queued() {
                break Ended::Released;
            }
            drained += 1;
        }
    };
    Clip { samples, ended }
}

#[cfg(test)]
mod tests {
    use std::collections::VecDeque;

    use super::*;

    struct Fake {
        rate: u32,
        chunks: VecDeque<Option<Vec<f32>>>,
        on_read: Option<Box<dyn FnMut() + Send>>,
    }

    impl AudioSource for Fake {
        fn sample_rate(&self) -> u32 {
            self.rate
        }

        fn read(&mut self, _timeout: Duration) -> Option<Vec<f32>> {
            if let Some(hook) = self.on_read.as_mut() {
                hook();
            }
            self.chunks.pop_front().unwrap_or(None)
        }
    }

    fn fake(rate: u32, chunks: Vec<Option<Vec<f32>>>) -> Fake {
        Fake {
            rate,
            chunks: chunks.into(),
            on_read: None,
        }
    }

    #[test]
    fn release_keeps_what_was_captured_and_resamples_to_16k() {
        let control = Control::default();
        let stopper = control.clone();
        let mut source = fake(
            48_000,
            vec![
                Some(vec![0.1; 48_000]),
                Some(vec![0.1; 24_000]),
                Some(vec![]),
            ],
        );
        let mut reads = 0;
        source.on_read = Some(Box::new(move || {
            reads += 1;
            if reads == 2 {
                stopper.stop();
            }
        }));
        let clip = record(&mut source, &control, MAX_CLIP, &mut |_| {});
        assert_eq!(clip.ended, Ended::Released);
        assert_eq!(clip.duration_ms(), 1500);
        assert!(clip.is_usable());
        assert_eq!(clip.to_wav().len(), 44 + clip.samples.len() * 2);
    }

    #[test]
    fn a_control_reports_its_cancel_to_every_clone() {
        let control = Control::default();
        let clone = control.clone();
        assert!(!clone.is_cancelled());
        control.cancel();
        assert!(clone.is_cancelled());
    }

    #[test]
    fn a_cancel_after_the_capture_returned_ends_the_clip_as_cancelled() {
        for samples in [16_000 * 2, 1600] {
            let control = Control::default();
            let clip = Clip {
                samples: vec![0.1; samples],
                ended: Ended::Released,
            };
            let kept = clip.clone().honoring_cancel(&control);
            assert_eq!(kept, clip, "no cancel changes nothing");
            control.cancel();
            let cancelled = clip.honoring_cancel(&control);
            assert_eq!(cancelled.ended, Ended::Cancelled, "{samples} samples");
            assert!(!cancelled.is_usable());
        }
    }

    #[test]
    fn cancel_discards_the_clip() {
        let control = Control::default();
        control.cancel();
        let mut source = fake(16_000, vec![Some(vec![0.1; 16_000])]);
        let clip = record(&mut source, &control, MAX_CLIP, &mut |_| {});
        assert_eq!(clip.ended, Ended::Cancelled);
        assert!(!clip.is_usable());
    }

    /// Stops at its first read and says more is queued while it has `reads`, or for ever with
    /// `endless`.
    struct Queued {
        reads: VecDeque<(u32, Vec<f32>)>,
        rate: u32,
        control: Control,
        endless: bool,
        read_count: usize,
    }

    fn queued(control: &Control, reads: Vec<(u32, Vec<f32>)>) -> Queued {
        Queued {
            reads: reads.into(),
            rate: 16_000,
            control: control.clone(),
            endless: false,
            read_count: 0,
        }
    }

    impl AudioSource for Queued {
        fn sample_rate(&self) -> u32 {
            self.rate
        }

        fn read(&mut self, _timeout: Duration) -> Option<Vec<f32>> {
            self.control.stop();
            self.read_count += 1;
            let Some((rate, chunk)) = self.reads.pop_front() else {
                return self.endless.then(Vec::new);
            };
            self.rate = rate;
            Some(chunk)
        }

        fn has_queued(&self) -> bool {
            self.endless || !self.reads.is_empty()
        }
    }

    #[test]
    fn a_release_reads_what_is_queued_up_to_the_new_device() {
        // The old device, the silence owed and the new device, each at its own rate (spec 851).
        let control = Control::default();
        let mut source = queued(
            &control,
            vec![
                (16_000, vec![]),
                (16_000, vec![0.5; 1600]),
                (16_000, vec![0.0; 800]),
                (48_000, vec![0.25; 4800]),
            ],
        );
        let clip = record(&mut source, &control, MAX_CLIP, &mut |_| {});
        assert_eq!(clip.ended, Ended::Released);
        assert_eq!(clip.duration_ms(), 250);
        assert!((clip.samples[3999] - 0.25).abs() < 0.01, "the new device");
    }

    #[test]
    fn a_source_that_always_has_something_queued_does_not_hold_the_clip() {
        let control = Control::default();
        let mut source = queued(&control, vec![]);
        source.endless = true;
        let clip = record(&mut source, &control, MAX_CLIP, &mut |_| {});
        assert_eq!(clip.ended, Ended::Released);
        // The read that asked for the stop, the one after it, and the drain.
        assert_eq!(source.read_count, 2 + DRAIN_READS);
    }

    #[test]
    fn the_drain_after_a_release_stops_at_the_cap() {
        let control = Control::default();
        let mut source = queued(&control, vec![(16_000, vec![0.1; 16_000]); 5]);
        let clip = record(&mut source, &control, Duration::from_secs(3), &mut |_| {});
        assert_eq!(clip.ended, Ended::Released);
        assert_eq!(clip.duration_ms(), 3000);
        // The third is a read of the drain: the one after the stop holds only two seconds.
        assert_eq!(source.read_count, 3);
    }

    #[test]
    fn a_cancel_during_the_drain_discards_the_clip() {
        let control = Control::default();
        let canceller = control.clone();
        let mut source = queued(&control, vec![(16_000, vec![0.1; 16_000]); 5]);
        let mut reads = 0;
        let clip = record(&mut source, &control, MAX_CLIP, &mut |_| {
            reads += 1;
            if reads == 3 {
                canceller.cancel();
            }
        });
        assert_eq!(clip.ended, Ended::Cancelled);
        assert!(!clip.is_usable());
        assert_eq!(source.read_count, 3);
    }

    #[test]
    fn the_cap_ends_the_clip_and_truncates_it() {
        let control = Control::default();
        let mut source = fake(16_000, vec![Some(vec![0.1; 16_000]); 5]);
        let clip = record(&mut source, &control, Duration::from_secs(2), &mut |_| {});
        assert_eq!(clip.ended, Ended::MaxDuration);
        assert_eq!(clip.duration_ms(), 2000);
    }

    #[test]
    fn five_minutes_are_recorded_and_fit_the_servers_ceiling() {
        let control = Control::default();
        let mut source = fake(16_000, vec![Some(vec![0.0; 16_000]); 310]);
        let clip = record(&mut source, &control, MAX_CLIP, &mut |_| {});
        assert_eq!(clip.ended, Ended::MaxDuration);
        assert_eq!(clip.duration_ms(), 300_000);
        assert_eq!(clip.to_wav().len(), 9_600_044);
    }

    #[test]
    fn a_vanished_source_ends_the_clip_and_a_tap_is_not_usable() {
        let control = Control::default();
        let mut source = fake(16_000, vec![Some(vec![0.1; 1600]), None]);
        let clip = record(&mut source, &control, MAX_CLIP, &mut |_| {});
        assert_eq!(clip.ended, Ended::SourceEnded);
        assert_eq!(clip.duration_ms(), 100);
        assert!(!clip.is_usable());
    }

    #[test]
    fn the_level_maps_minus_60_to_0_dbfs_onto_0_to_1() {
        assert_eq!(level_of(0.0), 0.0);
        assert_eq!(level_of(0.0001), 0.0);
        assert!((level_of(1.0) - 1.0).abs() < 1e-6);
        assert!((level_of(0.1) - 2.0 / 3.0).abs() < 1e-4, "-20 dBFS");
        assert!((level_of(0.01) - 1.0 / 3.0).abs() < 1e-4, "-40 dBFS");
        assert_eq!(level_of(0.001), 0.0, "-60 dBFS is the floor");
        assert_eq!(level_of(5.0), 1.0);
        assert_eq!(measure(&[]), (0.0, 0.0));
        let (level, peak) = measure(&[0.1, -0.1, 0.1, -0.1]);
        assert!((level - 2.0 / 3.0).abs() < 1e-4);
        assert!((peak - 2.0 / 3.0).abs() < 1e-4);
        let (level, peak) = measure(&[0.0, 0.0, 0.0, 1.0]);
        assert!(level < peak);
        assert!((peak - 1.0).abs() < 1e-6);
    }

    #[test]
    fn the_observer_sees_every_read_and_marks_the_first_chunk_with_samples() {
        let control = Control::default();
        let stopper = control.clone();
        let mut source = fake(
            16_000,
            vec![
                Some(vec![]),
                Some(vec![0.1; 800]),
                Some(vec![0.0; 800]),
                Some(vec![]),
            ],
        );
        let mut reads = 0;
        source.on_read = Some(Box::new(move || {
            reads += 1;
            if reads == 3 {
                stopper.stop();
            }
        }));
        let mut seen = Vec::new();
        record(&mut source, &control, MAX_CLIP, &mut |reading| {
            seen.push(reading)
        });
        // The read after the stop signal drains the device, and is observed too.
        assert_eq!(seen.len(), 4);
        assert_eq!(
            seen.iter().map(|reading| reading.first).collect::<Vec<_>>(),
            [false, true, false, false]
        );
        assert_eq!(
            seen.iter()
                .map(|reading| reading.captured_ms)
                .collect::<Vec<_>>(),
            [0, 50, 100, 100]
        );
        assert_eq!(seen[0].level, 0.0);
        assert!(seen[1].level > 0.5);
        assert_eq!(seen[2].level, 0.0);
    }
}
