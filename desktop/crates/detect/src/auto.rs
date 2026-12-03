//! Automatic recording: from per-app policies and meeting events to actions the app
//! executes (start, stop, ask, split). Pure; the app executes the actions and shows the visible
//! indicator.

use std::collections::BTreeMap;

use eclume_recorder::MeetingEvent;
use serde::{Deserialize, Serialize};

use crate::classify::AppKey;

/// What to do when a meeting starts in an app.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Policy {
    /// Record without asking (with a tray indicator and a notification).
    Auto,
    /// Ask the user through notification, tray and window.
    #[default]
    Ask,
    /// Do nothing.
    Ignore,
}

/// Policy when none is configured: ask, except for `outro` (dictation, voice recorder,
/// games), which is ignored.
pub fn default_policy(app: AppKey) -> Policy {
    match app {
        AppKey::Outro => Policy::Ignore,
        _ => Policy::Ask,
    }
}

/// What a meeting change does to the recording in progress.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ChangePolicy {
    /// Split automatic recordings, ask for manual ones.
    #[default]
    ByOrigin,
    /// Always split.
    Split,
    /// Always ask.
    Ask,
    /// Do nothing (the change marker still goes in).
    Ignore,
}

/// The `detection` section of the app config.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct DetectionConfig {
    #[serde(default = "enabled_by_default")]
    pub enabled: bool,
    /// Only policies the user changed; the rest comes from [`default_policy`].
    #[serde(default)]
    pub policies: BTreeMap<AppKey, Policy>,
    /// What a meeting change does; missing reads [`ChangePolicy::ByOrigin`].
    #[serde(default)]
    pub on_change: ChangePolicy,
}

fn enabled_by_default() -> bool {
    true
}

impl Default for DetectionConfig {
    fn default() -> Self {
        Self {
            enabled: true,
            policies: BTreeMap::new(),
            on_change: ChangePolicy::default(),
        }
    }
}

impl DetectionConfig {
    pub fn policy(&self, app: AppKey) -> Policy {
        self.policies
            .get(&app)
            .copied()
            .unwrap_or_else(|| default_policy(app))
    }
}

/// The ongoing recording from detection's point of view.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Recording {
    Idle,
    /// Started by the user: detection never stops it.
    Manual,
    /// Started by detection: stops when the meeting ends.
    Auto,
}

/// What the app should do.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Action {
    None,
    Start(AppKey),
    Stop,
    /// Ask whether to record this app's meeting.
    Ask(AppKey),
    /// Remove the pending question from the screen.
    Dismiss,
    /// Close the recording in progress and open the next one, same sources and origin.
    Split(AppKey),
    /// Ask whether to split the recording at this meeting change.
    AskSplit(AppKey),
}

/// A meeting change awaiting the person's answer: split or keep recording.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PendingSplit {
    pub app: AppKey,
    /// The new meeting's title, when known.
    pub title: Option<String>,
}

/// The automatic recording state machine.
#[derive(Clone, Debug, Default)]
pub struct AutoRecorder {
    meeting: Option<AppKey>,
    /// The ongoing meeting's title, when known.
    title: Option<String>,
    asking: Option<AppKey>,
    splitting: Option<PendingSplit>,
}

impl AutoRecorder {
    /// The ongoing meeting, if any.
    pub fn meeting(&self) -> Option<AppKey> {
        self.meeting
    }

    /// The ongoing meeting's title, when known.
    pub fn title(&self) -> Option<&str> {
        self.title.as_deref()
    }

    /// The question awaiting an answer, if any.
    pub fn pending_ask(&self) -> Option<AppKey> {
        self.asking
    }

    /// The split question awaiting an answer, if any.
    pub fn pending_split(&self) -> Option<&PendingSplit> {
        self.splitting.as_ref()
    }

    /// A detector event. A meeting triggers only once: the detector never repeats `Started`
    /// before `Ended`, so stopping manually or answering "Ignore" lasts until it ends — or until
    /// it changes into another meeting, which is a new one.
    pub fn on_event(
        &mut self,
        event: &MeetingEvent,
        config: &DetectionConfig,
        recording: Recording,
    ) -> Action {
        match event {
            MeetingEvent::Started { app, title } => {
                self.start_meeting(parse_app(app), title.clone(), config, recording)
            }
            MeetingEvent::Changed { app, title } => {
                let app = parse_app(app);
                if recording == Recording::Idle {
                    return self.start_meeting(app, title.clone(), config, recording);
                }
                self.meeting = Some(app);
                self.title = title.clone();
                self.asking = None;
                self.splitting = None;
                if !config.enabled {
                    return Action::None;
                }
                match (config.on_change, recording) {
                    (ChangePolicy::Ignore, _) => Action::None,
                    (ChangePolicy::Split, _) | (ChangePolicy::ByOrigin, Recording::Auto) => {
                        Action::Split(app)
                    }
                    _ => {
                        self.splitting = Some(PendingSplit {
                            app,
                            title: title.clone(),
                        });
                        Action::AskSplit(app)
                    }
                }
            }
            MeetingEvent::Ended => {
                self.meeting = None;
                self.title = None;
                let was_asking = self.asking.take().is_some() | self.splitting.take().is_some();
                if recording == Recording::Auto {
                    Action::Stop
                } else if was_asking {
                    Action::Dismiss
                } else {
                    Action::None
                }
            }
        }
    }

    /// A meeting begins (`Started`, or a change with nothing recording): the app's policy decides.
    fn start_meeting(
        &mut self,
        app: AppKey,
        title: Option<String>,
        config: &DetectionConfig,
        recording: Recording,
    ) -> Action {
        self.meeting = Some(app);
        self.title = title;
        self.asking = None;
        self.splitting = None;
        if !config.enabled || recording != Recording::Idle {
            return Action::None;
        }
        match config.policy(app) {
            Policy::Auto => Action::Start(app),
            Policy::Ask => {
                self.asking = Some(app);
                Action::Ask(app)
            }
            Policy::Ignore => Action::None,
        }
    }

    /// The person's answer to the split question: `true` splits, `false` keeps recording.
    pub fn answer_split(&mut self, split: bool, recording: Recording) -> Action {
        match self.splitting.take() {
            Some(pending) if split && recording != Recording::Idle => Action::Split(pending.app),
            Some(_) => Action::Dismiss,
            None => Action::None,
        }
    }

    /// The recording stopped: a pending split question no longer applies.
    pub fn on_recording_stopped(&mut self) -> Action {
        if self.splitting.take().is_some() {
            Action::Dismiss
        } else {
            Action::None
        }
    }

    /// The user's answer to the pending question: `true` records, `false` ignores this meeting.
    pub fn answer(&mut self, record: bool, recording: Recording) -> Action {
        match self.asking.take() {
            Some(app) if record && recording == Recording::Idle => Action::Start(app),
            Some(_) => Action::Dismiss,
            None => Action::None,
        }
    }

    /// The user started a recording manually: the pending question no longer applies.
    pub fn on_manual_start(&mut self) -> Action {
        if self.asking.take().is_some() {
            Action::Dismiss
        } else {
            Action::None
        }
    }

    /// Config changed: disabling detection, or changing the policy of the app being asked about
    /// from
    /// `ask`, removes the pending question.
    /// Disabling detection, or a change policy that splits or ignores, removes a pending split
    /// question too.
    pub fn on_config_change(&mut self, config: &DetectionConfig) -> Action {
        let mut dismissed = false;
        if let Some(app) = self.asking {
            if !config.enabled || config.policy(app) != Policy::Ask {
                self.asking = None;
                dismissed = true;
            }
        }
        if self.splitting.is_some()
            && (!config.enabled
                || matches!(config.on_change, ChangePolicy::Split | ChangePolicy::Ignore))
        {
            self.splitting = None;
            dismissed = true;
        }
        if dismissed {
            Action::Dismiss
        } else {
            Action::None
        }
    }
}

/// The detector's app key; an unknown app is `outro`.
fn parse_app(app: &str) -> AppKey {
    AppKey::parse(app).unwrap_or(AppKey::Outro)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn started(app: &str) -> MeetingEvent {
        MeetingEvent::Started {
            app: app.into(),
            title: None,
        }
    }

    fn changed(app: &str, title: Option<&str>) -> MeetingEvent {
        MeetingEvent::Changed {
            app: app.into(),
            title: title.map(str::to_string),
        }
    }

    fn config(pairs: &[(AppKey, Policy)]) -> DetectionConfig {
        DetectionConfig {
            enabled: true,
            policies: pairs.iter().copied().collect(),
            on_change: ChangePolicy::ByOrigin,
        }
    }

    fn on_change(policy: ChangePolicy) -> DetectionConfig {
        DetectionConfig {
            on_change: policy,
            ..DetectionConfig::default()
        }
    }

    #[test]
    fn change_splits_automatic_recordings_and_asks_for_manual_ones() {
        let config = DetectionConfig::default();
        let mut auto = AutoRecorder::default();
        auto.on_event(
            &MeetingEvent::Started {
                app: "teams".into(),
                title: Some("Weekly sync".into()),
            },
            &config,
            Recording::Auto,
        );
        assert_eq!(auto.title(), Some("Weekly sync"));
        assert_eq!(
            auto.on_event(
                &changed("teams", Some("Budget review")),
                &config,
                Recording::Auto
            ),
            Action::Split(AppKey::Teams)
        );
        assert_eq!(auto.title(), Some("Budget review"));
        assert_eq!(auto.pending_split(), None);
        assert_eq!(
            auto.on_event(
                &changed("teams", Some("Planning")),
                &config,
                Recording::Manual
            ),
            Action::AskSplit(AppKey::Teams)
        );
        assert_eq!(
            auto.pending_split(),
            Some(&PendingSplit {
                app: AppKey::Teams,
                title: Some("Planning".into())
            })
        );
        assert_eq!(
            auto.answer_split(true, Recording::Manual),
            Action::Split(AppKey::Teams)
        );
        assert_eq!(auto.pending_split(), None);
        assert_eq!(auto.answer_split(true, Recording::Manual), Action::None);
        // Keep: the question goes away and nothing splits.
        auto.on_event(&changed("teams", None), &config, Recording::Manual);
        assert_eq!(auto.answer_split(false, Recording::Manual), Action::Dismiss);
        assert_eq!(auto.pending_split(), None);
    }

    #[test]
    fn change_policy_overrides_the_origin() {
        let mut auto = AutoRecorder::default();
        assert_eq!(
            auto.on_event(
                &changed("zoom", None),
                &on_change(ChangePolicy::Split),
                Recording::Manual
            ),
            Action::Split(AppKey::Zoom)
        );
        assert_eq!(
            auto.on_event(
                &changed("zoom", None),
                &on_change(ChangePolicy::Ask),
                Recording::Auto
            ),
            Action::AskSplit(AppKey::Zoom)
        );
        assert_eq!(
            auto.on_event(
                &changed("zoom", None),
                &on_change(ChangePolicy::Ignore),
                Recording::Auto
            ),
            Action::None
        );
        assert_eq!(auto.pending_split(), None);
        let off = DetectionConfig {
            enabled: false,
            ..on_change(ChangePolicy::Split)
        };
        assert_eq!(
            auto.on_event(&changed("zoom", None), &off, Recording::Auto),
            Action::None
        );
    }

    #[test]
    fn change_with_nothing_recording_is_a_new_meeting() {
        let config = DetectionConfig::default();
        let mut auto = AutoRecorder::default();
        auto.on_event(&started("teams"), &config, Recording::Idle);
        assert_eq!(auto.answer(false, Recording::Idle), Action::Dismiss);
        // Ignoring one meeting does not silence the next.
        assert_eq!(
            auto.on_event(
                &changed("teams", Some("Budget review")),
                &config,
                Recording::Idle
            ),
            Action::Ask(AppKey::Teams)
        );
        assert_eq!(auto.title(), Some("Budget review"));
        let always = self::config(&[(AppKey::Teams, Policy::Auto)]);
        assert_eq!(
            auto.on_event(&changed("teams", None), &always, Recording::Idle),
            Action::Start(AppKey::Teams)
        );
    }

    #[test]
    fn split_question_goes_away_when_meeting_ends_recording_stops_or_policy_changes() {
        let config = DetectionConfig::default();
        let mut auto = AutoRecorder::default();
        auto.on_event(&changed("teams", None), &config, Recording::Manual);
        assert_eq!(
            auto.on_event(&MeetingEvent::Ended, &config, Recording::Manual),
            Action::Dismiss
        );
        assert_eq!(auto.pending_split(), None);
        assert_eq!(auto.title(), None);

        auto.on_event(&changed("teams", None), &config, Recording::Manual);
        assert_eq!(auto.on_recording_stopped(), Action::Dismiss);
        assert_eq!(auto.on_recording_stopped(), Action::None);

        auto.on_event(&changed("teams", None), &config, Recording::Manual);
        assert_eq!(auto.on_config_change(&config), Action::None);
        assert_eq!(
            auto.on_config_change(&on_change(ChangePolicy::Split)),
            Action::Dismiss
        );
        assert_eq!(auto.pending_split(), None);
        // A late answer after the recording stopped splits nothing.
        auto.on_event(&changed("teams", None), &config, Recording::Manual);
        assert_eq!(auto.answer_split(true, Recording::Idle), Action::Dismiss);
    }

    #[test]
    fn default_policies() {
        let config = DetectionConfig::default();
        assert!(config.enabled);
        assert_eq!(config.policy(AppKey::Teams), Policy::Ask);
        assert_eq!(config.policy(AppKey::Navegador), Policy::Ask);
        assert_eq!(config.policy(AppKey::Outro), Policy::Ignore);
        let custom = self::config(&[(AppKey::Outro, Policy::Auto)]);
        assert_eq!(custom.policy(AppKey::Outro), Policy::Auto);
    }

    #[test]
    fn auto_records_and_stops_at_meeting_end() {
        let config = config(&[(AppKey::Zoom, Policy::Auto)]);
        let mut auto = AutoRecorder::default();
        assert_eq!(
            auto.on_event(&started("zoom"), &config, Recording::Idle),
            Action::Start(AppKey::Zoom)
        );
        assert_eq!(auto.meeting(), Some(AppKey::Zoom));
        assert_eq!(
            auto.on_event(&MeetingEvent::Ended, &config, Recording::Auto),
            Action::Stop
        );
        assert_eq!(auto.meeting(), None);
    }

    #[test]
    fn whatsapp_call_has_its_own_policy() {
        let mut auto = AutoRecorder::default();
        assert_eq!(
            auto.on_event(
                &started("whatsapp"),
                &DetectionConfig::default(),
                Recording::Idle
            ),
            Action::Ask(AppKey::Whatsapp)
        );
        auto.on_event(
            &MeetingEvent::Ended,
            &DetectionConfig::default(),
            Recording::Idle,
        );
        let config = config(&[(AppKey::Whatsapp, Policy::Auto)]);
        assert_eq!(
            auto.on_event(&started("whatsapp"), &config, Recording::Idle),
            Action::Start(AppKey::Whatsapp)
        );
        assert_eq!(
            auto.on_event(&MeetingEvent::Ended, &config, Recording::Auto),
            Action::Stop
        );
    }

    #[test]
    fn manual_recording_is_never_stopped_or_replaced() {
        let config = config(&[(AppKey::Teams, Policy::Auto)]);
        let mut auto = AutoRecorder::default();
        assert_eq!(
            auto.on_event(&started("teams"), &config, Recording::Manual),
            Action::None
        );
        assert_eq!(
            auto.on_event(&MeetingEvent::Ended, &config, Recording::Manual),
            Action::None
        );
    }

    #[test]
    fn asking_waits_for_answer() {
        let config = DetectionConfig::default();
        let mut auto = AutoRecorder::default();
        assert_eq!(
            auto.on_event(&started("meet"), &config, Recording::Idle),
            Action::Ask(AppKey::Meet)
        );
        assert_eq!(auto.pending_ask(), Some(AppKey::Meet));
        assert_eq!(
            auto.answer(true, Recording::Idle),
            Action::Start(AppKey::Meet)
        );
        assert_eq!(auto.pending_ask(), None);
        assert_eq!(auto.answer(true, Recording::Idle), Action::None);
        // A recording accepted through the question is automatic: stops at the end.
        assert_eq!(
            auto.on_event(&MeetingEvent::Ended, &config, Recording::Auto),
            Action::Stop
        );
    }

    #[test]
    fn ignoring_question_lasts_until_meeting_end() {
        let config = DetectionConfig::default();
        let mut auto = AutoRecorder::default();
        auto.on_event(&started("teams"), &config, Recording::Idle);
        assert_eq!(auto.answer(false, Recording::Idle), Action::Dismiss);
        assert_eq!(auto.pending_ask(), None);
        assert_eq!(
            auto.on_event(&MeetingEvent::Ended, &config, Recording::Idle),
            Action::None
        );
    }

    #[test]
    fn question_disappears_when_meeting_ends_or_user_records_manually() {
        let config = DetectionConfig::default();
        let mut auto = AutoRecorder::default();
        auto.on_event(&started("zoom"), &config, Recording::Idle);
        assert_eq!(
            auto.on_event(&MeetingEvent::Ended, &config, Recording::Idle),
            Action::Dismiss
        );

        auto.on_event(&started("zoom"), &config, Recording::Idle);
        assert_eq!(auto.on_manual_start(), Action::Dismiss);
        assert_eq!(auto.on_manual_start(), Action::None);
        // A late answer when recording is already in progress does not start another.
        auto.on_event(&MeetingEvent::Ended, &config, Recording::Manual);
        auto.on_event(&started("zoom"), &config, Recording::Idle);
        assert_eq!(auto.answer(true, Recording::Manual), Action::Dismiss);
    }

    #[test]
    fn ignore_and_disabled_detection_do_nothing() {
        let mut auto = AutoRecorder::default();
        let ignore = config(&[(AppKey::Slack, Policy::Ignore)]);
        assert_eq!(
            auto.on_event(&started("slack"), &ignore, Recording::Idle),
            Action::None
        );
        let off = DetectionConfig {
            enabled: false,
            ..config(&[(AppKey::Teams, Policy::Auto)])
        };
        assert_eq!(
            auto.on_event(&started("teams"), &off, Recording::Idle),
            Action::None
        );
        // An unknown app falls back to `outro`, ignored by default.
        assert_eq!(
            auto.on_event(
                &started("skype"),
                &DetectionConfig::default(),
                Recording::Idle
            ),
            Action::None
        );
    }

    #[test]
    fn config_change_removes_pending_question() {
        let mut auto = AutoRecorder::default();
        auto.on_event(
            &started("teams"),
            &DetectionConfig::default(),
            Recording::Idle,
        );
        assert_eq!(
            auto.on_config_change(&DetectionConfig::default()),
            Action::None
        );
        let now_auto = config(&[(AppKey::Teams, Policy::Auto)]);
        assert_eq!(auto.on_config_change(&now_auto), Action::Dismiss);
        assert_eq!(auto.pending_ask(), None);
    }

    #[test]
    fn config_reads_partial_json_and_writes_readable_keys() {
        let config: DetectionConfig =
            serde_json::from_str(r#"{"policies": {"teams": "auto", "outro": "ask"}}"#).unwrap();
        assert!(config.enabled);
        assert_eq!(config.policy(AppKey::Teams), Policy::Auto);
        assert_eq!(config.policy(AppKey::Outro), Policy::Ask);
        assert_eq!(config.policy(AppKey::Zoom), Policy::Ask);
        assert_eq!(config.on_change, ChangePolicy::ByOrigin);
        let text = serde_json::to_string(&config).unwrap();
        assert!(text.contains(r#""teams":"auto""#), "{text}");
        assert!(text.contains(r#""on_change":"by_origin""#), "{text}");
        let split: DetectionConfig = serde_json::from_str(r#"{"on_change": "split"}"#).unwrap();
        assert_eq!(split.on_change, ChangePolicy::Split);
    }
}
