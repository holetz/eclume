//! Capturing one clip: pull the microphone until the person lets go, cancels, or the cap hits.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

use eclume_audio_capture::AudioSource;

use crate::wav;

/// The longest clip: the server refuses 120 s and 4 MiB, and a person holding a key longer is
/// almost certainly not dictating.
pub const MAX_CLIP: Duration = Duration::from_secs(100);
/// A clip shorter than this holds no speech worth sending.
pub const MIN_CLIP_MS: u64 = 300;

const POLL: Duration = Duration::from_millis(100);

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

    /// Worth sending: not cancelled, and long enough to hold a word.
    pub fn is_usable(&self) -> bool {
        self.ended != Ended::Cancelled && self.duration_ms() >= MIN_CLIP_MS
    }

    /// The WAV file the server receives.
    pub fn to_wav(&self) -> Vec<u8> {
        wav::encode(&self.samples)
    }
}

/// Reads `source` until `control` stops or cancels it, the source ends, or `max` of audio is held.
pub fn record(source: &mut dyn AudioSource, control: &Control, max: Duration) -> Clip {
    let limit = (max.as_secs_f64() * f64::from(wav::RATE)) as usize;
    let mut samples: Vec<f32> = Vec::new();
    let ended = loop {
        if control.cancel.load(Ordering::SeqCst) {
            break Ended::Cancelled;
        }
        let stopping = control.stop.load(Ordering::SeqCst);
        match source.read(POLL) {
            None => break Ended::SourceEnded,
            Some(chunk) => {
                samples.extend(wav::resample(&chunk, source.sample_rate(), wav::RATE));
            }
        }
        // One more read after the stop signal drains what the device already delivered.
        if stopping {
            break Ended::Released;
        }
        if samples.len() >= limit {
            samples.truncate(limit);
            break Ended::MaxDuration;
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
        let clip = record(&mut source, &control, MAX_CLIP);
        assert_eq!(clip.ended, Ended::Released);
        assert_eq!(clip.duration_ms(), 1500);
        assert!(clip.is_usable());
        assert_eq!(clip.to_wav().len(), 44 + clip.samples.len() * 2);
    }

    #[test]
    fn cancel_discards_the_clip() {
        let control = Control::default();
        control.cancel();
        let mut source = fake(16_000, vec![Some(vec![0.1; 16_000])]);
        let clip = record(&mut source, &control, MAX_CLIP);
        assert_eq!(clip.ended, Ended::Cancelled);
        assert!(!clip.is_usable());
    }

    #[test]
    fn the_cap_ends_the_clip_and_truncates_it() {
        let control = Control::default();
        let mut source = fake(16_000, vec![Some(vec![0.1; 16_000]); 5]);
        let clip = record(&mut source, &control, Duration::from_secs(2));
        assert_eq!(clip.ended, Ended::MaxDuration);
        assert_eq!(clip.duration_ms(), 2000);
    }

    #[test]
    fn a_vanished_source_ends_the_clip_and_a_tap_is_not_usable() {
        let control = Control::default();
        let mut source = fake(16_000, vec![Some(vec![0.1; 1600]), None]);
        let clip = record(&mut source, &control, MAX_CLIP);
        assert_eq!(clip.ended, Ended::SourceEnded);
        assert_eq!(clip.duration_ms(), 100);
        assert!(!clip.is_usable());
    }
}
