//! Meeting detection loop: polls the detector every second and executes what the automatic
//! recording state machine decides — start, stop, ask or split. What the browser extension says of
//! the calls on its pages is taken in between, so the end of a call does not wait for a poll.
//!
//! Never records without a visible indicator: automatic recording only starts with the tray
//! present, and its start also appears in a notification.

use std::time::Duration;

use eclume_detect::{Action, AppKey, DebounceConfig, DebouncedDetector, SystemSignals};
use eclume_recorder::{MeetingDetector, MeetingEvent};
use tauri::{AppHandle, Manager};

use crate::notify::Notice;
use crate::state::{AppState, Origin};

/// How often what the pages said is taken.
const PAGE_INTERVAL: Duration = Duration::from_millis(250);
/// The detector is polled at every so many of those: once a second.
const POLL_EVERY: u32 = 4;

/// Starts the detector thread.
pub fn spawn(app: AppHandle) {
    let spawned = std::thread::Builder::new()
        .name("eclume-deteccao".into())
        .spawn(move || {
            let mut detector =
                DebouncedDetector::new(SystemSignals::new(), DebounceConfig::default());
            let mut backoff = crate::supervise::Backoff::default();
            let mut ticks: u32 = 0;
            loop {
                std::thread::sleep(PAGE_INTERVAL);
                ticks = ticks.wrapping_add(1);
                crate::supervise::pass(&mut backoff, "meeting detection", || {
                    let pages = crate::page_calls::take();
                    let told = !pages.is_empty();
                    for page in pages {
                        if let Some(event) = detector.page(page) {
                            handle(&app, &event);
                        }
                    }
                    if told || ticks.is_multiple_of(POLL_EVERY) {
                        poll_once(&app, &mut detector);
                    }
                });
            }
        });
    if let Err(err) = spawned {
        log::error!("failed to start meeting detection: {err}");
    }
}

/// One detection pass: polls the detector and handles the event, if any.
fn poll_once(app: &AppHandle, detector: &mut DebouncedDetector<SystemSignals>) {
    let enabled = app.state::<AppState>().detection_enabled().unwrap_or(false);
    // When disabled, detection only tracks an already detected meeting to its end.
    if !enabled && detector.active().is_none() {
        return;
    }
    if let Some(event) = detector.poll() {
        handle(app, &event);
    }
}

fn handle(app: &AppHandle, event: &MeetingEvent) {
    log::info!("meeting: {event:?}");
    match app.state::<AppState>().on_meeting_event(event) {
        Ok(action) => execute(app, action),
        Err(err) => log::error!("failed to handle {event:?}: {err:#}"),
    }
}

/// The user's answer to the prompt (notification, tray or window). Opening devices can take
/// seconds: runs off the caller's thread.
pub fn answer(app: &AppHandle, record: bool) {
    let app = app.clone();
    std::thread::spawn(
        move || match app.state::<AppState>().answer_meeting(record) {
            Ok(action) => execute(&app, action),
            Err(err) => log::error!("failed to answer the prompt: {err:#}"),
        },
    );
}

/// Executes an action from the automatic recording state machine.
pub fn execute(app: &AppHandle, action: Action) {
    match action {
        Action::None => return,
        Action::Start(key) => start(app, key),
        Action::Stop => {
            match app.state::<AppState>().stop_recording() {
                Ok(recording) => crate::notify::show(Notice::MeetingEnded(recording.duration_ms)),
                Err(err) => log::error!("failed to stop automatic recording: {err:#}"),
            }
            crate::sync::nudge(app);
        }
        Action::Ask(key) => crate::notify::ask(app, key),
        // A detector split announces itself: the person did not ask for it.
        Action::Split(_) => crate::split_recording(app, true),
        Action::AskSplit(_) => {
            let title = app
                .state::<AppState>()
                .view()
                .ok()
                .and_then(|view| view.pending_split)
                .and_then(|question| question.title);
            crate::notify::ask_split(app, title.as_deref());
        }
        // The prompt disappears from the tray and window on the refresh below.
        Action::Dismiss => {}
    }
    crate::refresh_ui(app);
}

/// Executes the action of an answered split question: the person chose, so no notice.
pub fn execute_answer(app: &AppHandle, action: Action) {
    match action {
        Action::Split(_) => crate::split_recording(app, false),
        _ => crate::refresh_ui(app),
    }
}

fn start(app: &AppHandle, key: AppKey) {
    let state = app.state::<AppState>();
    if !crate::tray::is_visible(app) {
        log::warn!("automatic recording of {} refused: no tray", key.label());
        return;
    }
    let result = state.audio_choice().and_then(|choice| {
        state.start_recording_as(Origin::detected(key), || {
            crate::capture::open_sources(&choice)
        })
    });
    match result {
        Ok(()) => crate::notify::show(Notice::Recording(key)),
        Err(err) => log::error!("failed to start automatic recording: {err:#}"),
    }
}
