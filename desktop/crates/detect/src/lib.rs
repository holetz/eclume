//! Meeting detection for the eclume desktop app.
//!
//! OS signals (mic users, processes, window titles) become a [`Snapshot`];
//! [`classify`] decides whether there is a meeting and in which app; [`Debouncer`] turns it into
//! start, change and end `MeetingEvent`s (the meeting title, where the OS shows it, comes from
//! [`meeting_title`]); and [`AutoRecorder`] applies per-app policies and tells the app whether to
//! start, stop, ask or split. [`Guard`] watches a meeting recording that outlived its
//! meeting, went silent or passed a ceiling, and tells the app to ask or stop.

pub mod auto;
pub mod classify;
pub mod debounce;
pub mod guard;
pub mod platform;

pub use auto::{
    default_policy, Action, AutoRecorder, ChangePolicy, DetectionConfig, PendingSplit, Policy,
    Recording,
};
pub use classify::{
    classify, in_browser, is_self, meeting_title, wants_window_titles, AppKey, AudioClient,
    SignalSource, Snapshot,
};
pub use debounce::{DebounceConfig, DebouncedDetector, Debouncer, PageCall};
pub use guard::{Condition, Guard, GuardAction, GuardConfig, Observation, ANSWER_WITHIN};
pub use platform::SystemSignals;
