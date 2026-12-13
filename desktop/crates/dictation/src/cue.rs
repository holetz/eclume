//! The sound cues of a dictation (spec 629): a short sound when the microphone is really listening,
//! one when it stops and one when something failed.
//!
//! The cues are synthesised here, in code (no audio assets). Every cue is under 150 ms and its
//! envelope is zero at both ends, so it never clicks. Playing them is the desktop app's job; this
//! module is pure: samples in, samples out.

use std::f32::consts::PI;

use serde::{Deserialize, Serialize};

use crate::clip::Ended;

/// How long after a cue ends the clip stays muted: the speaker's output latency and the room.
pub const MUTE_MARGIN_MS: u64 = 50;

/// Which sound.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Cue {
    /// Rising: the microphone is really listening, speak now.
    Start,
    /// Falling: the capture ended and the clip goes to the server.
    Stop,
    /// Low and double: a failure, or no speech.
    Error,
}

/// How loud the cues are; the peak never goes above [`Volume::gain`].
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Volume {
    #[default]
    Low,
    Medium,
    High,
}

impl Volume {
    /// The peak amplitude, from 0 to 1.
    pub fn gain(self) -> f32 {
        match self {
            Self::Low => 0.12,
            Self::Medium => 0.3,
            Self::High => 0.6,
        }
    }
}

/// One tone of a cue: a sweep from `from` to `to` Hz over `ms`, then `gap_ms` of silence.
struct Tone {
    from: f32,
    to: f32,
    ms: u64,
    gap_ms: u64,
}

fn tones(cue: Cue) -> &'static [Tone] {
    match cue {
        Cue::Start => &[Tone {
            from: 600.0,
            to: 900.0,
            ms: 120,
            gap_ms: 0,
        }],
        Cue::Stop => &[Tone {
            from: 900.0,
            to: 600.0,
            ms: 120,
            gap_ms: 0,
        }],
        Cue::Error => &[
            Tone {
                from: 240.0,
                to: 240.0,
                ms: 60,
                gap_ms: 20,
            },
            Tone {
                from: 240.0,
                to: 240.0,
                ms: 60,
                gap_ms: 0,
            },
        ],
    }
}

/// How long the cue lasts, in milliseconds.
pub fn duration_ms(cue: Cue) -> u64 {
    tones(cue).iter().map(|tone| tone.ms + tone.gap_ms).sum()
}

fn frames(ms: u64, rate: u32) -> usize {
    (ms * u64::from(rate) / 1000) as usize
}

/// The cue as mono samples at `rate`, no louder than `volume`.
pub fn synthesize(cue: Cue, volume: Volume, rate: u32) -> Vec<f32> {
    let gain = volume.gain();
    let mut samples = Vec::with_capacity(frames(duration_ms(cue), rate));
    for tone in tones(cue) {
        let length = frames(tone.ms, rate);
        let mut phase = 0.0_f32;
        for index in 0..length {
            let progress = index as f32 / length as f32;
            let hz = tone.from + (tone.to - tone.from) * progress;
            // Hann window: exactly zero at the first sample and back to zero at the end.
            let envelope = (PI * progress).sin().powi(2);
            samples.push(gain * envelope * phase.sin());
            phase += 2.0 * PI * hz / rate as f32;
            if phase > 2.0 * PI {
                phase -= 2.0 * PI;
            }
        }
        samples.extend(std::iter::repeat_n(0.0, frames(tone.gap_ms, rate)));
    }
    samples
}

/// Whether a cue is played now: the setting is on and no meeting or voice note is being recorded
/// (the app captures system audio then, and the cue would enter the recording).
pub fn should_play(sounds: bool, recording: bool) -> bool {
    sounds && !recording
}

/// The cue for a capture that just ended: none for a cancel, the error for a clip too short to
/// hold speech, the stop otherwise.
pub fn cue_for_capture(ended: Ended, usable: bool) -> Option<Cue> {
    match (ended, usable) {
        (Ended::Cancelled, _) => None,
        (_, false) => Some(Cue::Error),
        (_, true) => Some(Cue::Stop),
    }
}

/// The cue for what the server work ended in: the error for a failure or no speech, nothing for a
/// delivery or a cancel.
pub fn cue_for_result(failed: bool, no_speech: bool, cancelled: bool) -> Option<Cue> {
    if cancelled {
        return None;
    }
    (failed || no_speech).then_some(Cue::Error)
}

/// Zeroes the part of `samples` (at `rate`) that was captured while a cue played: from
/// `from_ms` for the cue's length plus [`MUTE_MARGIN_MS`], so ASR never hears it.
pub fn mute_window(samples: &mut [f32], rate: u32, from_ms: u64, cue_ms: u64) {
    let start = frames(from_ms, rate).min(samples.len());
    let end = frames(from_ms + cue_ms + MUTE_MARGIN_MS, rate).min(samples.len());
    samples[start..end].fill(0.0);
}

#[cfg(test)]
mod tests {
    use super::*;

    const RATE: u32 = 48_000;

    #[test]
    fn every_cue_is_short_and_has_the_length_it_declares() {
        for cue in [Cue::Start, Cue::Stop, Cue::Error] {
            assert!(duration_ms(cue) < 150, "{cue:?}");
            let samples = synthesize(cue, Volume::Low, RATE);
            assert_eq!(samples.len(), frames(duration_ms(cue), RATE), "{cue:?}");
        }
    }

    #[test]
    fn the_peak_stays_at_or_below_the_volume() {
        for volume in [Volume::Low, Volume::Medium, Volume::High] {
            for cue in [Cue::Start, Cue::Stop, Cue::Error] {
                let peak = synthesize(cue, volume, RATE)
                    .iter()
                    .fold(0.0_f32, |top, sample| top.max(sample.abs()));
                assert!(peak <= volume.gain() + 1e-6, "{cue:?} {volume:?}");
                assert!(peak > volume.gain() * 0.5, "{cue:?} {volume:?} is audible");
            }
        }
        assert!(Volume::Low.gain() < Volume::Medium.gain());
        assert!(Volume::Medium.gain() < Volume::High.gain());
    }

    #[test]
    fn the_envelope_is_zero_at_both_ends() {
        for cue in [Cue::Start, Cue::Stop, Cue::Error] {
            let samples = synthesize(cue, Volume::High, RATE);
            assert_eq!(samples[0], 0.0, "{cue:?}");
            assert!(samples[samples.len() - 1].abs() < 1e-3, "{cue:?}");
        }
        // The error is double: the gap between its two beeps is silent.
        let error = synthesize(Cue::Error, Volume::High, RATE);
        let gap = frames(60, RATE) + frames(10, RATE);
        assert_eq!(error[gap], 0.0);
    }

    #[test]
    fn the_start_rises_and_the_stop_falls() {
        // Zero crossings in the first and the last third tell the pitch.
        let crossings = |part: &[f32]| part.windows(2).filter(|w| w[0] * w[1] < 0.0).count();
        let start = synthesize(Cue::Start, Volume::High, RATE);
        let third = start.len() / 3;
        assert!(crossings(&start[..third]) < crossings(&start[start.len() - third..]));
        let stop = synthesize(Cue::Stop, Volume::High, RATE);
        assert!(crossings(&stop[..third]) > crossings(&stop[stop.len() - third..]));
    }

    #[test]
    fn the_volume_reads_from_lowercase_and_defaults_to_low() {
        assert_eq!(Volume::default(), Volume::Low);
        assert_eq!(
            serde_json::from_str::<Volume>("\"medium\"").unwrap(),
            Volume::Medium
        );
        assert_eq!(serde_json::to_string(&Volume::High).unwrap(), "\"high\"");
    }

    #[test]
    fn the_cue_choice_follows_how_it_ended() {
        assert_eq!(cue_for_capture(Ended::Released, true), Some(Cue::Stop));
        assert_eq!(cue_for_capture(Ended::MaxDuration, true), Some(Cue::Stop));
        assert_eq!(cue_for_capture(Ended::Released, false), Some(Cue::Error));
        assert_eq!(cue_for_capture(Ended::SourceEnded, false), Some(Cue::Error));
        assert_eq!(cue_for_capture(Ended::Cancelled, false), None);
        assert_eq!(cue_for_capture(Ended::Cancelled, true), None);
        assert_eq!(cue_for_result(true, false, false), Some(Cue::Error));
        assert_eq!(cue_for_result(false, true, false), Some(Cue::Error));
        assert_eq!(cue_for_result(false, false, false), None);
        assert_eq!(cue_for_result(true, false, true), None);
    }

    #[test]
    fn no_cue_plays_while_a_recording_runs_or_the_sounds_are_off() {
        assert!(should_play(true, false));
        assert!(!should_play(true, true));
        assert!(!should_play(false, false));
        assert!(!should_play(false, true));
    }

    #[test]
    fn the_captured_window_of_the_start_cue_is_zeroed_with_its_margin() {
        let rate = 16_000;
        let mut samples = vec![0.5_f32; 16_000];
        // The cue starts at 100 ms and lasts 120 ms: 100 to 270 ms are muted.
        mute_window(&mut samples, rate, 100, 120);
        assert_eq!(samples[frames(100, rate) - 1], 0.5);
        assert_eq!(samples[frames(100, rate)], 0.0);
        assert_eq!(samples[frames(270, rate) - 1], 0.0);
        assert_eq!(samples[frames(270, rate)], 0.5);
        assert_eq!(
            samples.iter().filter(|sample| **sample == 0.0).count(),
            2720
        );
    }

    #[test]
    fn muting_past_the_end_of_a_short_clip_stays_inside_it() {
        let mut samples = vec![0.5_f32; 800];
        mute_window(&mut samples, 16_000, 20, 120);
        assert!(samples[..frames(20, 16_000)].iter().all(|s| *s == 0.5));
        assert!(samples[frames(20, 16_000)..].iter().all(|s| *s == 0.0));
        let mut none: Vec<f32> = Vec::new();
        mute_window(&mut none, 16_000, 500, 120);
        let mut later = vec![0.5_f32; 100];
        mute_window(&mut later, 16_000, 500, 120);
        assert!(later.iter().all(|s| *s == 0.5));
    }
}
