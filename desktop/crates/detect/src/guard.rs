//! Forgotten-recording guard: notices that a meeting recording outlived its meeting (meeting
//! over), that nobody has spoken for a long time (no voice) or that it passed a ceiling (too
//! long); asks, and stops it when nobody answers. Pure, with the clock injected: the app ticks it
//! about once a second with what the recording and detection observed, and executes the action.

use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

/// How long a question waits for an answer before the recording stops.
pub const ANSWER_WITHIN: Duration = Duration::from_secs(120);

const DEFAULT_MEETING_OVER_MINUTES: u32 = 3;
const DEFAULT_SILENCE_MINUTES: u32 = 15;
const DEFAULT_MAX_HOURS: u32 = 4;

/// The `guard` section of the app config. `null` in a threshold means "never" for that
/// condition; a missing one takes the default.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct GuardConfig {
    #[serde(default = "enabled_by_default")]
    pub enabled: bool,
    /// Minutes without a detected meeting, after the recording saw one.
    #[serde(default = "default_meeting_over")]
    pub meeting_over_minutes: Option<u32>,
    /// Minutes without sustained voice in the recorded mix.
    #[serde(default = "default_silence")]
    pub silence_minutes: Option<u32>,
    /// Hours of audio.
    #[serde(default = "default_max_hours")]
    pub max_hours: Option<u32>,
}

fn enabled_by_default() -> bool {
    true
}

fn default_meeting_over() -> Option<u32> {
    Some(DEFAULT_MEETING_OVER_MINUTES)
}

fn default_silence() -> Option<u32> {
    Some(DEFAULT_SILENCE_MINUTES)
}

fn default_max_hours() -> Option<u32> {
    Some(DEFAULT_MAX_HOURS)
}

impl Default for GuardConfig {
    fn default() -> Self {
        Self {
            enabled: true,
            meeting_over_minutes: default_meeting_over(),
            silence_minutes: default_silence(),
            max_hours: default_max_hours(),
        }
    }
}

impl GuardConfig {
    fn meeting_over(&self) -> Option<Duration> {
        let minutes = self.meeting_over_minutes.filter(|_| self.enabled)?;
        Some(Duration::from_secs(u64::from(minutes) * 60))
    }

    fn silence_ms(&self) -> Option<i64> {
        let minutes = self.silence_minutes.filter(|_| self.enabled)?;
        Some(i64::from(minutes) * 60_000)
    }

    fn max_ms(&self) -> Option<i64> {
        let hours = self.max_hours.filter(|_| self.enabled)?;
        Some(i64::from(hours) * 3_600_000)
    }
}

/// Why the guard asks, in precedence order.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Condition {
    /// The recording saw a meeting, and none has been detected for `meeting_over_minutes`.
    MeetingOver,
    /// No sustained voice for `silence_minutes`.
    NoVoice,
    /// The audio passed `max_hours` (another `max_hours` after each "keep recording").
    TooLong,
}

impl Condition {
    const ALL: [Self; 3] = [Self::MeetingOver, Self::NoVoice, Self::TooLong];
}

/// What the recording and detection observed at a tick.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Observation {
    /// Audio time recorded so far.
    pub audio_ms: i64,
    /// Audio time since the last sustained voice (since the start without any).
    pub silence_ms: i64,
    /// A meeting is detected now.
    pub meeting: bool,
}

impl Observation {
    /// Audio position where the current silence began.
    fn silence_start_ms(&self) -> i64 {
        self.audio_ms.saturating_sub(self.silence_ms).max(0)
    }
}

/// What the app should do.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum GuardAction {
    None,
    /// Ask whether to keep recording; `since_ms` is the audio position where the condition
    /// began (none for too long), where the app adds a marker.
    Ask {
        condition: Condition,
        since_ms: Option<i64>,
    },
    /// The asked condition no longer holds: remove the question.
    Withdraw,
    /// Nobody answered within [`ANSWER_WITHIN`]: stop the recording, dropping the audio after
    /// `cut_ms` when there is one: the later of the condition's start and the last voice, never
    /// 0 and never for too long.
    Stop {
        condition: Condition,
        cut_ms: Option<i64>,
    },
}

#[derive(Clone, Copy, Debug)]
struct Asking {
    condition: Condition,
    deadline: Instant,
    since_ms: Option<i64>,
}

/// The guard of one meeting recording.
#[derive(Clone, Debug, Default)]
pub struct Guard {
    saw_meeting: bool,
    /// Since when (wall clock), and from which audio position, no meeting has been detected
    /// after one was.
    meeting_gone: Option<(Instant, i64)>,
    /// "Keep recording" on meeting over, until a meeting is detected again.
    meeting_over_snoozed: bool,
    /// "Keep recording" on no voice: the silence start it covers, until voice is heard after it.
    no_voice_snoozed: Option<i64>,
    /// "Keep recording" answers on too long, each one adding `max_hours`.
    ceiling_keeps: u32,
    asking: Option<Asking>,
}

impl Guard {
    pub fn new() -> Self {
        Self::default()
    }

    /// The question awaiting an answer, if any.
    pub fn pending(&self) -> Option<Condition> {
        self.asking.map(|asking| asking.condition)
    }

    /// Time left to answer the pending question.
    pub fn stops_in(&self, now: Instant) -> Option<Duration> {
        self.asking
            .map(|asking| asking.deadline.saturating_duration_since(now))
    }

    /// One observation; returns what the app should do.
    pub fn tick(&mut self, now: Instant, obs: Observation, config: &GuardConfig) -> GuardAction {
        if obs.meeting {
            self.saw_meeting = true;
            self.meeting_gone = None;
            self.meeting_over_snoozed = false;
        } else if self.saw_meeting && self.meeting_gone.is_none() {
            self.meeting_gone = Some((now, obs.audio_ms));
        }
        if self
            .no_voice_snoozed
            .is_some_and(|since| obs.silence_start_ms() > since)
        {
            self.no_voice_snoozed = None;
        }

        if let Some(asking) = self.asking {
            if self.holds(asking.condition, now, &obs, config).is_none() {
                self.asking = None;
                return GuardAction::Withdraw;
            }
            if now < asking.deadline {
                return GuardAction::None;
            }
            self.asking = None;
            // Never cut at the very start: no voice heard at all may be a detector miss, and the
            // whole recording would go.
            let cut_ms = asking
                .since_ms
                .map(|since| since.max(obs.silence_start_ms()))
                .filter(|cut| *cut > 0);
            return GuardAction::Stop {
                condition: asking.condition,
                cut_ms,
            };
        }

        for condition in Condition::ALL {
            if let Some(since_ms) = self.holds(condition, now, &obs, config) {
                self.asking = Some(Asking {
                    condition,
                    deadline: now + ANSWER_WITHIN,
                    since_ms,
                });
                return GuardAction::Ask {
                    condition,
                    since_ms,
                };
            }
        }
        GuardAction::None
    }

    /// The answer to the pending question: `true` keeps recording and snoozes the condition,
    /// `false` (stop now) only clears it, and the app stops. Returns whether a question was
    /// pending.
    pub fn answer(&mut self, keep: bool) -> bool {
        let Some(asking) = self.asking.take() else {
            return false;
        };
        if keep {
            match asking.condition {
                Condition::MeetingOver => self.meeting_over_snoozed = true,
                Condition::NoVoice => self.no_voice_snoozed = asking.since_ms,
                Condition::TooLong => self.ceiling_keeps += 1,
            }
        }
        true
    }

    /// `Some(since_ms)` when `condition` holds now and is not snoozed.
    fn holds(
        &self,
        condition: Condition,
        now: Instant,
        obs: &Observation,
        config: &GuardConfig,
    ) -> Option<Option<i64>> {
        match condition {
            Condition::MeetingOver => {
                let limit = config.meeting_over()?;
                let (since, at_ms) = self.meeting_gone?;
                (!self.meeting_over_snoozed && now.duration_since(since) >= limit)
                    .then_some(Some(at_ms))
            }
            Condition::NoVoice => {
                let limit = config.silence_ms()?;
                (self.no_voice_snoozed.is_none() && obs.silence_ms >= limit)
                    .then_some(Some(obs.silence_start_ms()))
            }
            Condition::TooLong => {
                let max = config.max_ms()?;
                let ceiling = max.saturating_mul(i64::from(self.ceiling_keeps) + 1);
                (obs.audio_ms >= ceiling).then_some(None)
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const MIN: i64 = 60_000;

    /// A recording driven second by second: wall clock and audio time advance together.
    struct Run {
        guard: Guard,
        config: GuardConfig,
        start: Instant,
        audio_ms: i64,
        last_voice_ms: i64,
        meeting: bool,
    }

    impl Run {
        fn new(config: GuardConfig) -> Self {
            Self {
                guard: Guard::new(),
                config,
                start: Instant::now(),
                audio_ms: 0,
                last_voice_ms: 0,
                meeting: false,
            }
        }

        fn now(&self) -> Instant {
            self.start + Duration::from_millis(u64::try_from(self.audio_ms).unwrap())
        }

        fn tick(&mut self) -> GuardAction {
            let obs = Observation {
                audio_ms: self.audio_ms,
                silence_ms: self.audio_ms - self.last_voice_ms,
                meeting: self.meeting,
            };
            self.guard.tick(self.now(), obs, &self.config)
        }

        /// Advances `ms`, ticking every second; `voice` keeps the voice going. Returns every
        /// action other than `None`, with the audio position where it happened.
        fn run(&mut self, ms: i64, voice: bool) -> Vec<(i64, GuardAction)> {
            let mut actions = Vec::new();
            for _ in 0..ms / 1_000 {
                self.audio_ms += 1_000;
                if voice {
                    self.last_voice_ms = self.audio_ms;
                }
                let action = self.tick();
                if action != GuardAction::None {
                    actions.push((self.audio_ms, action));
                }
            }
            actions
        }
    }

    #[test]
    fn meeting_over_asks_only_after_a_meeting_was_seen() {
        let mut run = Run::new(GuardConfig::default());
        assert!(
            run.run(60 * MIN, true).is_empty(),
            "no meeting, no question"
        );

        let mut run = Run::new(GuardConfig::default());
        run.meeting = true;
        assert!(run.run(10 * MIN, true).is_empty());
        run.meeting = false;
        // The first tick without the meeting is 1 s after it ended.
        let actions = run.run(3 * MIN + 1_000, true);
        assert_eq!(
            actions,
            [(
                13 * MIN + 1_000,
                GuardAction::Ask {
                    condition: Condition::MeetingOver,
                    since_ms: Some(10 * MIN + 1_000),
                }
            )]
        );
        assert_eq!(run.guard.pending(), Some(Condition::MeetingOver));
        assert_eq!(run.guard.stops_in(run.now()), Some(ANSWER_WITHIN));
    }

    #[test]
    fn unanswered_question_stops_at_the_deadline_with_the_cut() {
        let mut run = Run::new(GuardConfig::default());
        run.meeting = true;
        run.run(5 * MIN, true);
        run.meeting = false;
        // People kept talking for a minute after the meeting ended, then left.
        run.run(MIN, true);
        let actions = run.run(4 * MIN + 1_000, false);
        assert_eq!(actions.len(), 2, "{actions:?}");
        assert_eq!(
            actions[1],
            (
                10 * MIN + 1_000,
                GuardAction::Stop {
                    condition: Condition::MeetingOver,
                    cut_ms: Some(6 * MIN),
                }
            )
        );
        assert_eq!(run.guard.pending(), None);
    }

    #[test]
    fn question_is_withdrawn_when_the_condition_clears() {
        let mut run = Run::new(GuardConfig::default());
        run.meeting = true;
        run.run(MIN, true);
        run.meeting = false;
        run.run(3 * MIN + 1_000, true);
        assert_eq!(run.guard.pending(), Some(Condition::MeetingOver));
        run.meeting = true;
        assert_eq!(
            run.run(1_000, true),
            [(4 * MIN + 2_000, GuardAction::Withdraw)]
        );
        assert_eq!(run.guard.pending(), None);
    }

    #[test]
    fn keep_recording_snoozes_meeting_over_until_a_new_meeting() {
        let mut run = Run::new(GuardConfig::default());
        run.meeting = true;
        run.run(MIN, true);
        run.meeting = false;
        run.run(3 * MIN + 1_000, true);
        assert!(run.guard.answer(true));
        assert!(run.run(30 * MIN, true).is_empty());

        run.meeting = true;
        run.run(MIN, true);
        run.meeting = false;
        let actions = run.run(3 * MIN + 1_000, true);
        assert!(matches!(
            actions.as_slice(),
            [(
                _,
                GuardAction::Ask {
                    condition: Condition::MeetingOver,
                    ..
                }
            )]
        ));
    }

    #[test]
    fn no_voice_asks_after_the_silence_and_keep_waits_for_voice() {
        let mut run = Run::new(GuardConfig::default());
        run.run(2 * MIN, true);
        let actions = run.run(15 * MIN, false);
        assert_eq!(
            actions,
            [(
                17 * MIN,
                GuardAction::Ask {
                    condition: Condition::NoVoice,
                    since_ms: Some(2 * MIN),
                }
            )]
        );
        assert!(run.guard.answer(true));
        assert!(run.run(60 * MIN, false).is_empty(), "snoozed until voice");

        run.run(1_000, true);
        let actions = run.run(15 * MIN, false);
        assert_eq!(actions.len(), 1, "{actions:?}");
        assert!(matches!(
            actions[0].1,
            GuardAction::Ask {
                condition: Condition::NoVoice,
                ..
            }
        ));
    }

    #[test]
    fn no_voice_ever_heard_stops_without_a_cut() {
        let mut run = Run::new(GuardConfig::default());
        let actions = run.run(17 * MIN, false);
        assert_eq!(
            actions.last(),
            Some(&(
                17 * MIN,
                GuardAction::Stop {
                    condition: Condition::NoVoice,
                    cut_ms: None,
                }
            ))
        );
    }

    #[test]
    fn stop_now_clears_the_question_without_snoozing() {
        let mut run = Run::new(GuardConfig::default());
        run.run(15 * MIN, false);
        assert_eq!(run.guard.pending(), Some(Condition::NoVoice));
        assert!(run.guard.answer(false));
        assert!(!run.guard.answer(false), "nothing pending any more");
    }

    #[test]
    fn too_long_asks_at_the_ceiling_without_a_cut_and_keep_adds_another() {
        let config = GuardConfig {
            silence_minutes: None,
            ..GuardConfig::default()
        };
        let mut run = Run::new(config);
        let actions = run.run(4 * 60 * MIN, true);
        assert_eq!(
            actions,
            [(
                4 * 60 * MIN,
                GuardAction::Ask {
                    condition: Condition::TooLong,
                    since_ms: None,
                }
            )]
        );
        assert!(run.guard.answer(true));
        let actions = run.run(4 * 60 * MIN, true);
        assert_eq!(actions.len(), 1, "{actions:?}");
        let actions = run.run(2 * MIN, true);
        assert_eq!(
            actions,
            [(
                8 * 60 * MIN + 2 * MIN,
                GuardAction::Stop {
                    condition: Condition::TooLong,
                    cut_ms: None,
                }
            )]
        );
    }

    #[test]
    fn one_question_at_a_time_and_meeting_over_first() {
        // Silent during the meeting: no voice holds at 15 min, before the meeting is over for
        // 3 min (16:01), and the meeting-over question waits for it.
        let mut run = Run::new(GuardConfig::default());
        run.meeting = true;
        run.run(13 * MIN, false);
        run.meeting = false;
        let actions = run.run(3 * MIN, false);
        assert_eq!(
            actions,
            [(
                15 * MIN,
                GuardAction::Ask {
                    condition: Condition::NoVoice,
                    since_ms: Some(0),
                }
            )]
        );

        // Both start to hold on the same tick: meeting over wins.
        let start = Instant::now();
        let config = GuardConfig::default();
        let mut guard = Guard::new();
        let obs = |audio_ms, silence_ms, meeting| Observation {
            audio_ms,
            silence_ms,
            meeting,
        };
        assert_eq!(
            guard.tick(start, obs(0, 0, true), &config),
            GuardAction::None
        );
        let gone = start + Duration::from_secs(1);
        assert_eq!(
            guard.tick(gone, obs(1_000, 1_000, false), &config),
            GuardAction::None
        );
        let later = gone + Duration::from_secs(180);
        assert_eq!(
            guard.tick(later, obs(20 * MIN, 15 * MIN, false), &config),
            GuardAction::Ask {
                condition: Condition::MeetingOver,
                since_ms: Some(1_000),
            }
        );
    }

    #[test]
    fn disabled_or_never_does_not_ask() {
        let off = GuardConfig {
            enabled: false,
            ..GuardConfig::default()
        };
        let mut run = Run::new(off);
        run.meeting = true;
        run.run(MIN, false);
        run.meeting = false;
        assert!(run.run(10 * 60 * MIN, false).is_empty());

        let never = GuardConfig {
            enabled: true,
            meeting_over_minutes: None,
            silence_minutes: None,
            max_hours: None,
        };
        let mut run = Run::new(never);
        run.meeting = true;
        run.run(MIN, false);
        run.meeting = false;
        assert!(run.run(10 * 60 * MIN, false).is_empty());
    }

    #[test]
    fn disabling_withdraws_the_pending_question() {
        let mut run = Run::new(GuardConfig::default());
        run.run(15 * MIN, false);
        assert_eq!(run.guard.pending(), Some(Condition::NoVoice));
        run.config.enabled = false;
        assert_eq!(
            run.run(1_000, false),
            [(15 * MIN + 1_000, GuardAction::Withdraw)]
        );
    }

    #[test]
    fn config_defaults_and_never() {
        let parsed: GuardConfig = serde_json::from_str("{}").unwrap();
        assert_eq!(parsed, GuardConfig::default());
        assert_eq!(
            (
                parsed.enabled,
                parsed.meeting_over_minutes,
                parsed.silence_minutes,
                parsed.max_hours
            ),
            (true, Some(3), Some(15), Some(4))
        );
        let never: GuardConfig =
            serde_json::from_str(r#"{"enabled": true, "silence_minutes": null}"#).unwrap();
        assert_eq!(never.silence_minutes, None);
        assert_eq!(never.meeting_over_minutes, Some(3));
        assert_eq!(
            serde_json::to_value(Condition::MeetingOver).unwrap(),
            "meeting_over"
        );
    }
}
