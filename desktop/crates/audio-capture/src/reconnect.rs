//! A reconnecting source: when the device's ring buffer closes (stream error, unplugged device,
//! Bluetooth profile switch) or a follower requests a switch, it releases the old ring and reopens
//! through the opener on a separate thread, waiting 0.5 s and doubling up to 5 s, retrying as long
//! as
//! the recording exists. While reconnecting, it delivers silence at wall-clock pace at the last
//! rate:
//! the track does not fall behind, and its duration matches the meeting.
//! On a switch, the old ring is cut when the new device opens and read to its end before the new one.
//! The silence owed to a disconnected device runs to the instant the new one opened and comes before
//! its first sample, however late the recording thread reads.
//! Contract: docs/standards/code/desktop-gravacao.md §Sources.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, Receiver, TryRecvError};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use anyhow::Result;

use crate::ring::RingSource;
use crate::{AudioSource, SourceState};

const FIRST_WAIT: Duration = Duration::from_millis(500);
const MAX_WAIT: Duration = Duration::from_secs(5);

/// Opens (or reopens) the device and returns its ring buffer.
pub type Opener = Box<dyn FnMut() -> Result<RingSource> + Send>;

/// A source wrapping an opener that reopens the device when it disconnects.
pub struct Reconnecting {
    open: Arc<Mutex<Opener>>,
    current: Option<RingSource>,
    /// The newly opened ring buffer, waiting for `owed` to go out and `current` to be read to its
    /// end.
    next: Option<RingSource>,
    /// Silence still due before `next`, at `rate`: from the disconnection to its opening.
    owed: Vec<f32>,
    /// The last ring buffer's rate, used for silence during reconnection.
    rate: u32,
    /// When the device disconnected, and how many silent samples have been emitted since.
    lost: Option<(Instant, u64)>,
    /// The ongoing reopen attempt, on a separate thread: its result and when it was ready.
    pending: Option<Receiver<(Result<RingSource>, Instant)>>,
    next_try: Instant,
    wait: Duration,
    /// Dropped samples from already released ring buffers.
    dropped_before: u64,
    /// Set by a follower when the active device should switch (the OS default changed).
    switch: Option<Arc<AtomicBool>>,
}

impl Reconnecting {
    /// Opens the device for the first time; a failure here is an error for the recording caller.
    pub fn open(mut open: Opener) -> Result<Self> {
        let first = open()?;
        Ok(Self {
            rate: first.sample_rate(),
            current: Some(first),
            next: None,
            owed: Vec::new(),
            open: Arc::new(Mutex::new(open)),
            lost: None,
            pending: None,
            next_try: Instant::now(),
            wait: FIRST_WAIT,
            dropped_before: 0,
            switch: None,
        })
    }

    /// Connects a follower's switch request: when it becomes `true`, the source reopens.
    pub fn with_switch(mut self, switch: Arc<AtomicBool>) -> Self {
        self.switch = Some(switch);
        self
    }

    /// Releases the current ring buffer on a separate thread: tearing down a failed driver may take
    /// time, and the recording loop does not wait for it.
    fn release(&mut self) {
        if let Some(ring) = self.current.take() {
            self.dropped_before += ring.dropped_samples();
            let _ = std::thread::Builder::new()
                .name("eclume-solta".into())
                .spawn(move || drop(ring));
        }
    }

    /// The device disconnected: releases the ring buffer and starts reconnecting immediately.
    fn lose(&mut self, now: Instant) {
        self.release();
        if self.lost.is_none() {
            log::warn!("audio device disconnected; trying to reopen");
            self.lost = Some((now, 0));
        }
        self.wait = FIRST_WAIT;
        self.next_try = now;
    }

    /// Starts reopening on a separate thread so the recording loop does not wait for the driver.
    fn try_reopen(&mut self) {
        let (tx, rx) = mpsc::channel();
        let open = Arc::clone(&self.open);
        let old = self.current.as_ref().map(RingSource::cutter);
        let spawned = std::thread::Builder::new()
            .name("eclume-reabre".into())
            .spawn(move || {
                let result = match open.lock() {
                    Ok(mut open) => open(),
                    Err(_) => Err(anyhow::anyhow!("abridor envenenado por um pânico")),
                };
                let opened = Instant::now();
                // Cut here, not on the recording thread, which may be stalled: the old ring ends
                // where the new one starts.
                if let (Ok(_), Some(old)) = (&result, old) {
                    old.cut();
                }
                let _ = tx.send((result, opened));
            });
        match spawned {
            Ok(_) => self.pending = Some(rx),
            Err(err) => log::warn!("failed to create device reopening thread: {err}"),
        }
    }

    /// Receives the result of the ongoing reopen attempt, if available.
    fn poll_pending(&mut self, now: Instant) {
        let Some(rx) = &self.pending else {
            return;
        };
        let (result, opened) = match rx.try_recv() {
            Ok(received) => received,
            Err(TryRecvError::Empty) => return,
            Err(TryRecvError::Disconnected) => {
                (Err(anyhow::anyhow!("a reabertura parou no meio")), now)
            }
        };
        self.pending = None;
        match result {
            Ok(ring) => {
                // Up to the opening, not to `now`: the new ring holds what came after it, and the
                // recording thread may have stalled since.
                self.owed = self.silence(opened);
                if let Some((since, _)) = self.lost.take() {
                    log::info!(
                        "audio device back after {:?}",
                        opened.saturating_duration_since(since)
                    );
                }
                self.next = Some(ring);
                self.wait = FIRST_WAIT;
            }
            Err(err) => {
                log::warn!(
                    "reopening device failed ({err:#}); retrying in {:?}",
                    self.wait
                );
                self.next_try = now + self.wait;
                self.wait = (self.wait * 2).min(MAX_WAIT);
            }
        }
    }

    /// Silence due since disconnection, at the last rate.
    fn silence(&mut self, now: Instant) -> Vec<f32> {
        let Some((since, emitted)) = &mut self.lost else {
            return Vec::new();
        };
        let due = (now - *since).as_secs_f64() * f64::from(self.rate);
        let due = due as u64;
        let missing = due.saturating_sub(*emitted);
        *emitted = due.max(*emitted);
        vec![0.0; usize::try_from(missing).unwrap_or(0)]
    }
}

impl AudioSource for Reconnecting {
    fn sample_rate(&self) -> u32 {
        self.current
            .as_ref()
            .map_or(self.rate, AudioSource::sample_rate)
    }

    fn read(&mut self, timeout: Duration) -> Option<Vec<f32>> {
        let now = Instant::now();
        if self.pending.is_none()
            && self.next.is_none()
            && self
                .switch
                .as_ref()
                .is_some_and(|switch| switch.swap(false, Ordering::AcqRel))
        {
            // Device switch: reopens now, keeping the current ring buffer until the new one
            // arrives.
            self.try_reopen();
        }
        self.poll_pending(now);
        if self.next.is_some() {
            if !self.owed.is_empty() {
                return Some(std::mem::take(&mut self.owed));
            }
            // The old ring is cut: once it gives nothing, it has been read to its end.
            let old = self
                .current
                .as_mut()
                .and_then(|ring| ring.read(Duration::ZERO));
            if let Some(samples) = old.filter(|samples| !samples.is_empty()) {
                return Some(samples);
            }
            self.release();
            self.current = self.next.take();
            if let Some(ring) = &self.current {
                self.rate = ring.sample_rate();
            }
        }
        if let Some(ring) = self.current.as_mut() {
            if let Some(samples) = ring.read(timeout) {
                return Some(samples);
            }
            self.lose(Instant::now());
        }
        let now = Instant::now();
        if self.pending.is_none() && now >= self.next_try {
            self.try_reopen();
        }
        // Waits as a real read would, and delivers silence for the interval.
        std::thread::sleep(timeout);
        let now = Instant::now();
        self.poll_pending(now);
        Some(self.silence(now))
    }

    fn has_queued(&self) -> bool {
        self.next.is_some()
    }

    fn state(&self) -> SourceState {
        match self.lost {
            Some((since, _)) => SourceState::Reconnecting { since },
            None => SourceState::Live,
        }
    }

    fn dropped_samples(&self) -> u64 {
        self.dropped_before
            + self
                .current
                .as_ref()
                .map_or(0, AudioSource::dropped_samples)
    }
}

#[cfg(test)]
mod tests {
    use std::collections::VecDeque;

    use super::*;
    use crate::ring::{self, RingWriter};

    /// A scripted opener: each call takes the next result from the queue and gives the opened ring
    /// buffer's writer to the test.
    fn scripted(
        script: Vec<Result<u32, &'static str>>,
    ) -> (Opener, Arc<Mutex<VecDeque<RingWriter>>>) {
        let writers = Arc::new(Mutex::new(VecDeque::new()));
        let mut script: VecDeque<_> = script.into();
        let out = Arc::clone(&writers);
        let opener: Opener = Box::new(move || match script.pop_front() {
            Some(Ok(rate)) => {
                let (writer, source) = ring::channel(1 << 12, rate);
                out.lock().unwrap().push_back(writer);
                Ok(source)
            }
            Some(Err(message)) => Err(anyhow::anyhow!(message)),
            None => Err(anyhow::anyhow!("sem dispositivo")),
        });
        (opener, writers)
    }

    #[test]
    fn reconnect_delivers_silence_and_returns_to_device() {
        let (opener, writers) = scripted(vec![Ok(16_000), Err("sumiu"), Ok(8_000)]);
        let mut source = Reconnecting::open(opener).unwrap();
        writers.lock().unwrap()[0].push_interleaved(160, 1, |_| 0.5);
        assert_eq!(source.read(Duration::from_millis(10)).unwrap().len(), 160);
        assert_eq!(source.state(), SourceState::Live);

        // The device stream disconnects.
        writers.lock().unwrap()[0].close();
        let started = Instant::now();
        let mut silence = 0;
        while started.elapsed() < Duration::from_millis(1_200) {
            let chunk = source.read(Duration::from_millis(10)).unwrap();
            assert!(chunk.iter().all(|s| *s == 0.0));
            silence += chunk.len();
            if source.state() == SourceState::Live {
                break;
            }
        }
        // The first reopen fails; the second, 0.5 s later, returns at 8 kHz.
        assert_eq!(source.state(), SourceState::Live);
        let elapsed = started.elapsed().as_secs_f64();
        // Silence at wall-clock pace, at 16 kHz (the last rate before disconnection).
        let expected = elapsed * 16_000.0;
        assert!(
            (silence as f64) > expected * 0.8 && (silence as f64) <= expected * 1.05,
            "{silence} silent samples in {elapsed:.2} s"
        );
        writers.lock().unwrap()[1].push_interleaved(80, 1, |_| 0.25);
        // What was still owed up to the opening, at the old rate; then the device, at its own.
        let owed = source.read(Duration::from_millis(10)).unwrap();
        assert!(owed.iter().all(|s| *s == 0.0));
        assert_eq!(source.sample_rate(), 16_000);
        let back = source.read(Duration::from_millis(10)).unwrap();
        assert_eq!(back, vec![0.25; 80]);
        assert_eq!(source.sample_rate(), 8_000);
    }

    #[test]
    fn reconnect_reports_disconnection_and_sums_dropped_samples() {
        let (opener, writers) = scripted(vec![Ok(16_000)]);
        let mut source = Reconnecting::open(opener).unwrap();
        // Ring buffer of 4096: 5000 samples drop 904.
        writers.lock().unwrap()[0].push_interleaved(5_000, 1, |_| 0.1);
        assert_eq!(source.dropped_samples(), 904);
        writers.lock().unwrap()[0].close();
        while source.read(Duration::ZERO).is_some_and(|c| !c.is_empty()) {}
        let SourceState::Reconnecting { since } = source.state() else {
            panic!("expected reconnecting");
        };
        assert!(since.elapsed() < Duration::from_secs(1));
        assert_eq!(source.dropped_samples(), 904);
    }

    #[test]
    fn reconnect_switches_when_follower_requests() {
        let (opener, writers) = scripted(vec![Ok(16_000), Ok(48_000)]);
        let switch = Arc::new(AtomicBool::new(false));
        let mut source = Reconnecting::open(opener)
            .unwrap()
            .with_switch(Arc::clone(&switch));
        switch.store(true, Ordering::Release);
        let started = Instant::now();
        while source.sample_rate() != 48_000 && started.elapsed() < Duration::from_secs(2) {
            source.read(Duration::from_millis(10)).unwrap();
        }
        assert_eq!(source.sample_rate(), 48_000);
        assert_eq!(source.state(), SourceState::Live);
        assert_eq!(writers.lock().unwrap().len(), 2);
    }

    /// Audio the old ring still holds when the new device arrives (a recording thread that stalled
    /// after the switch was asked), gap included, is read first and at its own rate (spec 843).
    #[test]
    fn switch_reads_the_old_ring_to_its_end_before_the_new_one() {
        let writers = Arc::new(Mutex::new(VecDeque::new()));
        let out = Arc::clone(&writers);
        // The second open waits for the test, so the unread audio is in place before it returns.
        let (gate, wait) = mpsc::channel::<()>();
        let mut rates: VecDeque<u32> = [16_000, 48_000].into();
        let opener: Opener = Box::new(move || {
            let rate = rates
                .pop_front()
                .ok_or_else(|| anyhow::anyhow!("sem dispositivo"))?;
            if rate == 48_000 {
                wait.recv()?;
            }
            let (writer, source) = ring::channel(1 << 12, rate);
            out.lock().unwrap().push_back(writer);
            Ok(source)
        });
        let switch = Arc::new(AtomicBool::new(false));
        let mut source = Reconnecting::open(opener)
            .unwrap()
            .with_switch(Arc::clone(&switch));
        switch.store(true, Ordering::Release);
        assert_eq!(source.read(Duration::ZERO), Some(Vec::new()));

        // Ring buffer of 4096: 5000 samples leave a gap of 904 still open.
        writers.lock().unwrap()[0].push_interleaved(5_000, 1, |_| 0.5);
        gate.send(()).unwrap();
        std::thread::sleep(Duration::from_millis(200));
        writers.lock().unwrap()[1].push_interleaved(80, 1, |_| 0.25);

        let old = source.read(Duration::ZERO).unwrap();
        assert_eq!(source.sample_rate(), 16_000);
        assert_eq!(old.len(), 5_000);
        assert!(old[..4_096].iter().all(|s| *s == 0.5));
        assert!(old[4_096..].iter().all(|s| *s == 0.0));
        assert_eq!(source.dropped_samples(), 904);

        assert_eq!(source.read(Duration::ZERO), Some(vec![0.25; 80]));
        assert_eq!(source.sample_rate(), 48_000);
        assert_eq!(source.state(), SourceState::Live);
        assert_eq!(source.dropped_samples(), 904);
    }

    /// An opener for a device that goes away: 16 kHz first, then `failures` refused reopens, then a
    /// reopen that waits for the gate, the time the new device takes to open, and returns at 8 kHz
    /// with 80 samples already captured.
    fn gated(failures: usize) -> (Opener, Arc<Mutex<VecDeque<RingWriter>>>, mpsc::Sender<()>) {
        let writers = Arc::new(Mutex::new(VecDeque::new()));
        let out = Arc::clone(&writers);
        let (gate, wait) = mpsc::channel::<()>();
        let mut calls = 0;
        let opener: Opener = Box::new(move || {
            calls += 1;
            if calls > 1 && calls <= 1 + failures {
                return Err(anyhow::anyhow!("sumiu"));
            }
            let rate = if calls == 1 { 16_000 } else { 8_000 };
            if calls > 1 {
                wait.recv()?;
            }
            let (mut writer, source) = ring::channel(1 << 12, rate);
            if calls > 1 {
                writer.push_interleaved(80, 1, |_| 0.25);
            }
            out.lock().unwrap().push_back(writer);
            Ok(source)
        });
        (opener, writers, gate)
    }

    /// Samples of 16 kHz in `time`.
    fn at_old_rate(time: Duration) -> usize {
        (time.as_secs_f64() * 16_000.0) as usize
    }

    #[test]
    fn device_back_during_a_stall_leaves_silence_up_to_its_opening() {
        let (opener, writers, gate) = gated(0);
        let mut source = Reconnecting::open(opener).unwrap();
        writers.lock().unwrap()[0].close();
        let before_loss = Instant::now();
        let mut silence = source.read(Duration::ZERO).unwrap().len();
        let after_loss = Instant::now();

        // The recording thread stalls; the device opens 300 ms into the stall.
        std::thread::sleep(Duration::from_millis(300));
        let before_open = Instant::now();
        gate.send(()).unwrap();
        std::thread::sleep(Duration::from_millis(600));

        let owed = source.read(Duration::ZERO).unwrap();
        assert_eq!(source.sample_rate(), 16_000);
        assert!(owed.iter().all(|s| *s == 0.0));
        assert!(source.has_queued());
        silence += owed.len();
        let least = at_old_rate(before_open - after_loss);
        let most = at_old_rate(before_open - before_loss + Duration::from_millis(150));
        assert!(
            (least.saturating_sub(1)..=most).contains(&silence),
            "{silence} silent samples, {least} to {most} due"
        );

        assert_eq!(source.read(Duration::ZERO), Some(vec![0.25; 80]));
        assert_eq!(source.sample_rate(), 8_000);
        assert_eq!(source.state(), SourceState::Live);
        assert!(!source.has_queued());
        assert_eq!(source.read(Duration::ZERO), Some(Vec::new()));
    }

    /// The device comes back while the recording thread keeps reading: the silence is as long as
    /// the time away, none of it counted twice. With `asked`, a reopen fails and a switch is asked
    /// while the device is away.
    fn returns_without_a_stall(asked: bool) {
        let (opener, writers, gate) = gated(usize::from(asked));
        let switch = Arc::new(AtomicBool::new(false));
        let mut source = Reconnecting::open(opener)
            .unwrap()
            .with_switch(Arc::clone(&switch));
        writers.lock().unwrap()[0].close();
        let before_loss = Instant::now();
        let mut silence = source.read(Duration::ZERO).unwrap().len();
        let after_loss = Instant::now();
        if asked {
            std::thread::sleep(Duration::from_millis(50));
            silence += source.read(Duration::ZERO).unwrap().len();
            switch.store(true, Ordering::Release);
        }
        while after_loss.elapsed() < Duration::from_millis(300) {
            silence += source.read(Duration::from_millis(5)).unwrap().len();
        }
        let before_open = Instant::now();
        gate.send(()).unwrap();
        loop {
            assert!(before_open.elapsed() < Duration::from_secs(2), "not back");
            let chunk = source.read(Duration::from_millis(5)).unwrap();
            if chunk.first().is_some_and(|s| *s != 0.0) {
                assert_eq!(chunk, vec![0.25; 80]);
                assert_eq!(source.sample_rate(), 8_000);
                break;
            }
            assert!(chunk.iter().all(|s| *s == 0.0));
            assert!(chunk.is_empty() || source.sample_rate() == 16_000);
            silence += chunk.len();
        }
        // 20 ms of slack below: the last interval before the return.
        let least = at_old_rate(before_open - after_loss - Duration::from_millis(20));
        let most = at_old_rate(before_open - before_loss + Duration::from_millis(150));
        assert!(
            (least..=most).contains(&silence),
            "{silence} silent samples, {least} to {most} due"
        );
        assert_eq!(source.state(), SourceState::Live);
    }

    #[test]
    fn device_back_without_a_stall_counts_no_silence_twice() {
        returns_without_a_stall(false);
    }

    #[test]
    fn switch_asked_while_the_device_is_away_counts_no_silence_twice() {
        returns_without_a_stall(true);
    }
}
