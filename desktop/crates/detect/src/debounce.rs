//! Detection debounce: a meeting only starts after a few continuous seconds of signal and only
//! ends after a longer silence, so brief mic releases (device switches, reconnection)
//! do not open and close recordings. While a meeting lasts, a back-to-back hop to another
//! meeting (a new meeting window title, or the app leaving the mic and coming back) is a change.

use std::time::{Duration, Instant};

use eclume_recorder::{MeetingDetector, MeetingEvent};

use crate::classify::{classify, meeting_title, AppKey, SignalSource};

/// A change is only announced this long after the meeting (or the last change) began.
pub const CHANGE_WARMUP: Duration = Duration::from_secs(60);
/// A new meeting title must stay the current one this long before it counts as a change.
pub const TITLE_STABLE: Duration = Duration::from_secs(5);
/// The meeting app away from the mic at least this long, and back before the meeting ends, is a
/// rejoin.
pub const REJOIN_GAP: Duration = Duration::from_secs(3);

/// How long the signal must last to start, or be absent to end.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct DebounceConfig {
    pub start_after: Duration,
    pub end_after: Duration,
}

impl Default for DebounceConfig {
    fn default() -> Self {
        Self {
            start_after: Duration::from_secs(3),
            end_after: Duration::from_secs(15),
        }
    }
}

/// The ongoing meeting.
#[derive(Clone, Debug)]
struct Meeting {
    app: AppKey,
    /// When it started, or when the last change made it a new meeting.
    since: Instant,
    /// Its title, when known.
    title: Option<String>,
    /// A different title seen since the given instant, waiting to be stable.
    candidate: Option<(String, Instant)>,
    /// Titles a change already announced: none is announced twice.
    announced: Vec<String>,
}

/// Turns classification at each instant into meeting start, change and end events.
#[derive(Clone, Debug)]
pub struct Debouncer {
    config: DebounceConfig,
    /// Since when detection has been continuous, before the meeting starts.
    present_since: Option<Instant>,
    /// Since when detection has been absent, during an ongoing meeting.
    absent_since: Option<Instant>,
    active: Option<Meeting>,
}

impl Debouncer {
    pub fn new(config: DebounceConfig) -> Self {
        Self {
            config,
            present_since: None,
            absent_since: None,
            active: None,
        }
    }

    /// The ongoing meeting, after debounce.
    pub fn active(&self) -> Option<AppKey> {
        self.active.as_ref().map(|meeting| meeting.app)
    }

    /// Records the classification and the meeting title observed at `now`. The app announced at
    /// the start is from the last observation; an app switch during the meeting does not
    /// generate an event, a meeting change does (see [`Self::change`]).
    pub fn observe(
        &mut self,
        now: Instant,
        detection: Option<AppKey>,
        title: Option<&str>,
    ) -> Option<MeetingEvent> {
        let Some(meeting) = self.active.as_mut() else {
            return self.await_start(now, detection, title);
        };
        match detection {
            Some(app) => {
                let gap = self
                    .absent_since
                    .take()
                    .map(|since| now.duration_since(since));
                Self::change(meeting, now, app, gap, title)
            }
            None => {
                let since = *self.absent_since.get_or_insert(now);
                if now.duration_since(since) < self.config.end_after {
                    return None;
                }
                self.absent_since = None;
                self.active = None;
                Some(MeetingEvent::Ended)
            }
        }
    }

    /// No meeting yet: starts one after [`DebounceConfig::start_after`] of continuous signal.
    fn await_start(
        &mut self,
        now: Instant,
        detection: Option<AppKey>,
        title: Option<&str>,
    ) -> Option<MeetingEvent> {
        let Some(app) = detection else {
            self.present_since = None;
            return None;
        };
        let since = *self.present_since.get_or_insert(now);
        if now.duration_since(since) < self.config.start_after {
            return None;
        }
        self.present_since = None;
        let title = title.map(str::to_string);
        self.active = Some(Meeting {
            app,
            since: now,
            title: title.clone(),
            candidate: None,
            announced: Vec::new(),
        });
        Some(MeetingEvent::Started {
            app: app.as_str().to_string(),
            title,
        })
    }

    /// A change, at least [`CHANGE_WARMUP`] into the meeting: a title different from the
    /// meeting's, current for [`TITLE_STABLE`] and never announced; or, with no title known at
    /// all, the app back on the mic after at least [`REJOIN_GAP`] away. With a known title only
    /// the title decides, so rejoining the same meeting is no change. A meeting with no title
    /// takes the first one it sees, silently.
    fn change(
        meeting: &mut Meeting,
        now: Instant,
        app: AppKey,
        gap: Option<Duration>,
        title: Option<&str>,
    ) -> Option<MeetingEvent> {
        let warm = now.duration_since(meeting.since) >= CHANGE_WARMUP;
        let rejoined =
            gap.is_some_and(|gap| gap >= REJOIN_GAP) && title.is_none() && meeting.title.is_none();
        match title {
            None => meeting.candidate = None,
            Some(title) if meeting.title.is_none() => {
                meeting.title = Some(title.to_string());
                meeting.candidate = None;
            }
            Some(title) if meeting.title.as_deref() == Some(title) => meeting.candidate = None,
            Some(title) => {
                if meeting.candidate.as_ref().map(|(seen, _)| seen.as_str()) != Some(title) {
                    meeting.candidate = Some((title.to_string(), now));
                }
            }
        }
        let stable = meeting.candidate.as_ref().filter(|(seen, at)| {
            now.duration_since(*at) >= TITLE_STABLE && !meeting.announced.contains(seen)
        });
        let next = match (warm, stable) {
            (true, Some((seen, _))) => Some(seen.clone()),
            (true, None) if rejoined => None,
            _ => return None,
        };
        meeting.app = app;
        meeting.since = now;
        meeting.title = next.clone();
        meeting.candidate = None;
        meeting.announced.extend(next.clone());
        Some(MeetingEvent::Changed {
            app: app.as_str().to_string(),
            title: next,
        })
    }
}

/// `MeetingDetector` over a signal source: each `poll` takes a snapshot, classifies it and passes
/// it through debounce. The clock is injectable for tests.
pub struct DebouncedDetector<S> {
    source: S,
    debouncer: Debouncer,
    clock: Box<dyn FnMut() -> Instant + Send>,
    /// Last failure logged, to avoid repeating the same one every second.
    last_error: Option<String>,
}

impl<S: SignalSource> DebouncedDetector<S> {
    pub fn new(source: S, config: DebounceConfig) -> Self {
        Self::with_clock(source, config, Instant::now)
    }

    pub fn with_clock(
        source: S,
        config: DebounceConfig,
        clock: impl FnMut() -> Instant + Send + 'static,
    ) -> Self {
        Self {
            source,
            debouncer: Debouncer::new(config),
            clock: Box::new(clock),
            last_error: None,
        }
    }

    pub fn active(&self) -> Option<AppKey> {
        self.debouncer.active()
    }
}

impl<S: SignalSource> MeetingDetector for DebouncedDetector<S> {
    fn poll(&mut self) -> Option<MeetingEvent> {
        let now = (self.clock)();
        match self.source.snapshot() {
            Ok(snapshot) => {
                self.last_error = None;
                let app = classify(&snapshot);
                let title = app.and_then(|app| meeting_title(app, &snapshot.window_titles));
                self.debouncer.observe(now, app, title.as_deref())
            }
            // No signal at this instant: counts as neither presence nor absence.
            Err(err) => {
                let message = format!("{err:#}");
                if self.last_error.as_deref() != Some(message.as_str()) {
                    log::warn!("failed to read meeting signals: {message}");
                    self.last_error = Some(message);
                }
                None
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use std::sync::{Arc, Mutex};

    use super::*;
    use crate::classify::{AudioClient, Snapshot};

    fn secs(start: Instant, s: u64) -> Instant {
        start + Duration::from_secs(s)
    }

    #[test]
    fn starts_only_after_continuous_signal() {
        let t0 = Instant::now();
        let mut d = Debouncer::new(DebounceConfig::default());
        assert_eq!(d.observe(t0, Some(AppKey::Teams), None), None);
        assert_eq!(d.observe(secs(t0, 2), Some(AppKey::Teams), None), None);
        // A gap resets the count.
        assert_eq!(d.observe(secs(t0, 2), None, None), None);
        assert_eq!(d.observe(secs(t0, 4), Some(AppKey::Teams), None), None);
        assert_eq!(d.observe(secs(t0, 6), Some(AppKey::Teams), None), None);
        assert_eq!(
            d.observe(secs(t0, 7), Some(AppKey::Teams), None),
            Some(MeetingEvent::Started {
                app: "teams".into(),
                title: None
            })
        );
        assert_eq!(d.active(), Some(AppKey::Teams));
        assert_eq!(d.observe(secs(t0, 8), Some(AppKey::Teams), None), None);
    }

    #[test]
    fn ends_only_after_long_silence() {
        let t0 = Instant::now();
        let mut d = Debouncer::new(DebounceConfig::default());
        d.observe(t0, Some(AppKey::Zoom), None);
        assert!(d.observe(secs(t0, 3), Some(AppKey::Zoom), None).is_some());
        // The mic releases for 10 s and returns: the meeting continues.
        assert_eq!(d.observe(secs(t0, 10), None, None), None);
        assert_eq!(d.observe(secs(t0, 20), None, None), None);
        assert_eq!(d.observe(secs(t0, 21), Some(AppKey::Zoom), None), None);
        assert_eq!(d.observe(secs(t0, 30), None, None), None);
        assert_eq!(d.observe(secs(t0, 44), None, None), None);
        assert_eq!(
            d.observe(secs(t0, 45), None, None),
            Some(MeetingEvent::Ended)
        );
        assert_eq!(d.active(), None);
        assert_eq!(d.observe(secs(t0, 60), None, None), None);
    }

    #[test]
    fn app_switch_mid_meeting_emits_no_event_and_announces_last_app() {
        let t0 = Instant::now();
        let mut d = Debouncer::new(DebounceConfig::default());
        d.observe(t0, Some(AppKey::Navegador), None);
        assert_eq!(
            d.observe(secs(t0, 3), Some(AppKey::Meet), None),
            Some(MeetingEvent::Started {
                app: "meet".into(),
                title: None
            })
        );
        assert_eq!(d.observe(secs(t0, 4), Some(AppKey::Navegador), None), None);
        assert_eq!(d.active(), Some(AppKey::Meet));
    }

    /// A Teams meeting started at t=3 s with `title`.
    fn teams_meeting(t0: Instant, title: Option<&str>) -> Debouncer {
        let mut d = Debouncer::new(DebounceConfig::default());
        d.observe(t0, Some(AppKey::Teams), title);
        assert_eq!(
            d.observe(secs(t0, 3), Some(AppKey::Teams), title),
            Some(MeetingEvent::Started {
                app: "teams".into(),
                title: title.map(str::to_string)
            })
        );
        d
    }

    fn changed(app: &str, title: Option<&str>) -> Option<MeetingEvent> {
        Some(MeetingEvent::Changed {
            app: app.into(),
            title: title.map(str::to_string),
        })
    }

    #[test]
    fn back_to_back_teams_meetings_change_once_per_title() {
        let t0 = Instant::now();
        let mut d = teams_meeting(t0, Some("Weekly sync"));
        let teams = Some(AppKey::Teams);
        assert_eq!(d.observe(secs(t0, 99), teams, Some("Weekly sync")), None);
        // The next meeting's window: a change once its title holds for 5 s.
        assert_eq!(d.observe(secs(t0, 100), teams, Some("Budget review")), None);
        assert_eq!(d.observe(secs(t0, 104), teams, Some("Budget review")), None);
        assert_eq!(
            d.observe(secs(t0, 105), teams, Some("Budget review")),
            changed("teams", Some("Budget review"))
        );
        assert_eq!(d.observe(secs(t0, 106), teams, Some("Budget review")), None);
        assert_eq!(d.active(), Some(AppKey::Teams));
        // Back to the first meeting, a minute later: a title never announced, so a change.
        assert_eq!(d.observe(secs(t0, 200), teams, Some("Weekly sync")), None);
        assert_eq!(
            d.observe(secs(t0, 205), teams, Some("Weekly sync")),
            changed("teams", Some("Weekly sync"))
        );
        // "Budget review" was announced already: never again.
        assert_eq!(d.observe(secs(t0, 300), teams, Some("Budget review")), None);
        assert_eq!(d.observe(secs(t0, 400), teams, Some("Budget review")), None);
    }

    #[test]
    fn no_change_in_the_first_minute_and_a_title_must_hold() {
        let t0 = Instant::now();
        let mut d = teams_meeting(t0, Some("Weekly sync"));
        let teams = Some(AppKey::Teams);
        assert_eq!(d.observe(secs(t0, 10), teams, Some("Budget review")), None);
        assert_eq!(d.observe(secs(t0, 20), teams, Some("Budget review")), None);
        assert_eq!(d.observe(secs(t0, 62), teams, Some("Budget review")), None);
        assert_eq!(
            d.observe(secs(t0, 63), teams, Some("Budget review")),
            changed("teams", Some("Budget review"))
        );
        // An unreadable or ambiguous instant restarts the 5 s.
        assert_eq!(d.observe(secs(t0, 200), teams, Some("Planning")), None);
        assert_eq!(d.observe(secs(t0, 202), teams, None), None);
        assert_eq!(d.observe(secs(t0, 203), teams, Some("Planning")), None);
        assert_eq!(d.observe(secs(t0, 207), teams, Some("Planning")), None);
        assert_eq!(
            d.observe(secs(t0, 208), teams, Some("Planning")),
            changed("teams", Some("Planning"))
        );
    }

    #[test]
    fn a_first_title_is_adopted_silently() {
        let t0 = Instant::now();
        let mut d = teams_meeting(t0, None);
        let teams = Some(AppKey::Teams);
        for s in 100..=110 {
            assert_eq!(d.observe(secs(t0, s), teams, Some("Weekly sync")), None);
        }
        assert_eq!(d.observe(secs(t0, 200), teams, Some("Budget review")), None);
        assert_eq!(
            d.observe(secs(t0, 205), teams, Some("Budget review")),
            changed("teams", Some("Budget review"))
        );
    }

    #[test]
    fn rejoin_without_a_title_is_a_change() {
        let t0 = Instant::now();
        let mut d = Debouncer::new(DebounceConfig::default());
        let zoom = Some(AppKey::Zoom);
        d.observe(t0, zoom, None);
        assert!(d.observe(secs(t0, 3), zoom, None).is_some());
        // Within the first minute a rejoin is the same meeting.
        assert_eq!(d.observe(secs(t0, 30), None, None), None);
        assert_eq!(d.observe(secs(t0, 35), zoom, None), None);
        // A 2 s release is a device switch, not a rejoin.
        assert_eq!(d.observe(secs(t0, 100), None, None), None);
        assert_eq!(d.observe(secs(t0, 102), zoom, None), None);
        // 4 s away and back: the next meeting.
        assert_eq!(d.observe(secs(t0, 110), None, None), None);
        assert_eq!(d.observe(secs(t0, 114), zoom, None), changed("zoom", None));
        // 15 s away still ends it.
        assert_eq!(d.observe(secs(t0, 200), None, None), None);
        assert_eq!(
            d.observe(secs(t0, 215), None, None),
            Some(MeetingEvent::Ended)
        );
    }

    #[test]
    fn rejoin_with_a_known_title_is_left_to_the_title() {
        let t0 = Instant::now();
        let mut d = teams_meeting(t0, Some("Weekly sync"));
        let teams = Some(AppKey::Teams);
        assert_eq!(d.observe(secs(t0, 100), None, None), None);
        assert_eq!(d.observe(secs(t0, 105), teams, Some("Weekly sync")), None);
        // Back without a readable title: still no change while a title is known.
        assert_eq!(d.observe(secs(t0, 120), None, None), None);
        assert_eq!(d.observe(secs(t0, 125), teams, None), None);
    }

    struct Scripted(Vec<anyhow::Result<Snapshot>>);

    impl SignalSource for Scripted {
        fn snapshot(&mut self) -> anyhow::Result<Snapshot> {
            if self.0.is_empty() {
                Ok(Snapshot::default())
            } else {
                self.0.remove(0)
            }
        }
    }

    #[test]
    fn detector_reports_a_teams_hop_from_window_titles() {
        let teams = |title: &str| {
            Ok(Snapshot {
                mic_users: vec![AudioClient::new("ms-teams", "Microsoft Teams")],
                window_titles: vec![
                    "Chat | Contoso | Microsoft Teams".into(),
                    format!("{title} | Microsoft Teams"),
                ],
                ..Snapshot::default()
            })
        };
        let script: Vec<_> = (0..80)
            .map(|t| {
                teams(if t < 70 {
                    "Weekly sync"
                } else {
                    "Budget review"
                })
            })
            .collect();
        let t0 = Instant::now();
        let tick = Arc::new(Mutex::new(0_u64));
        let clock_tick = Arc::clone(&tick);
        let mut detector =
            DebouncedDetector::with_clock(Scripted(script), DebounceConfig::default(), move || {
                let mut n = clock_tick.lock().unwrap();
                let now = t0 + Duration::from_secs(*n);
                *n += 1;
                now
            });
        let events: Vec<(u64, MeetingEvent)> = (0..80)
            .filter_map(|t| detector.poll().map(|event| (t, event)))
            .collect();
        assert_eq!(
            events,
            vec![
                (
                    3,
                    MeetingEvent::Started {
                        app: "teams".into(),
                        title: Some("Weekly sync".into())
                    }
                ),
                (
                    75,
                    MeetingEvent::Changed {
                        app: "teams".into(),
                        title: Some("Budget review".into())
                    }
                ),
            ]
        );
    }

    #[test]
    fn detector_classifies_each_snapshot_and_ignores_read_failure() {
        let teams = || {
            Ok(Snapshot {
                mic_users: vec![AudioClient::new("ms-teams", "Microsoft Teams")],
                ..Snapshot::default()
            })
        };
        let script = vec![
            teams(),
            Err(anyhow::anyhow!("pulse fora")),
            teams(),
            teams(),
        ];
        let t0 = Instant::now();
        let tick = Arc::new(Mutex::new(0_u64));
        let clock_tick = Arc::clone(&tick);
        let mut detector =
            DebouncedDetector::with_clock(Scripted(script), DebounceConfig::default(), move || {
                let mut n = clock_tick.lock().unwrap();
                let now = t0 + Duration::from_secs(*n);
                *n += 1;
                now
            });
        assert_eq!(detector.poll(), None); // t=0, starts counting
        assert_eq!(detector.poll(), None); // t=1, failure: ignored
        assert_eq!(detector.poll(), None); // t=2
        assert_eq!(
            detector.poll(),
            Some(MeetingEvent::Started {
                app: "teams".into(),
                title: None
            })
        ); // t=3
        assert_eq!(detector.active(), Some(AppKey::Teams));
    }
}
