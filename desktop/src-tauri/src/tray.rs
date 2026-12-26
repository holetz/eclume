//! System tray: an icon per state and a menu of quick actions.
//!
//! On Linux (AppIndicator), clicking the icon only opens the menu, so every action lives there —
//! including the detected meeting question, which adds two items while waiting for a response, and
//! the Recent section, with the latest recordings and an action submenu for each. Dictation lives
//! here too: the icon, its label and the status line follow a dictation in progress, and the menu
//! opens the dictation window or cancels the dictation (the dictation indicator window, where the
//! system allows it, is `indicator.rs`).
//!
//! The tray updates in two ways. [`refresh`] reads the whole state and rebuilds the menu when it
//! changed. [`tick`] is the light one, for the level and the time of a dictation that listens: it
//! only touches the icon, the label and the tooltip, and never the menu, which closes when rebuilt.

use std::sync::Mutex;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use eclume_detect::AppKey;
use eclume_dictation::clip::MAX_CLIP;
use eclume_recorder::Kind;
use tauri::image::Image;
use tauri::menu::{Menu, MenuEvent, MenuItem, PredefinedMenuItem, Submenu};
use tauri::tray::{TrayIcon, TrayIconBuilder};
use tauri::{AppHandle, Manager, Wry};

use crate::dictation::{Live, Phase, Stage};
use crate::i18n::{fill, Locale};
use crate::recent::{TrayAction, TraySection};
use crate::shortcuts::Shortcuts;
use crate::state::{AppState, AppStatus, StatusView};

const TRAY_ID: &str = "eclume";
const MENU_STATUS: &str = "status";
const MENU_TOGGLE: &str = "toggle";
const MENU_NOTE: &str = "note";
const MENU_MARKER: &str = "marker";
const MENU_IMPORT: &str = "import";
const MENU_ASK_RECORD: &str = "ask-record";
const MENU_ASK_IGNORE: &str = "ask-ignore";
const MENU_GUARD_KEEP: &str = "guard-keep";
const MENU_GUARD_STOP: &str = "guard-stop";
const MENU_SPLIT: &str = "split";
const MENU_SPLIT_DO: &str = "split-do";
const MENU_SPLIT_KEEP: &str = "split-keep";
const MENU_OPEN_WEB: &str = "open-web";
const MENU_SHOW: &str = "show";
const MENU_DICTATION_WINDOW: &str = "dictation-window";
const MENU_DICTATION_CANCEL: &str = "dictation-cancel";
const MENU_DICTATION_RETRY: &str = "dictation-retry";
const MENU_QUIT: &str = "quit";
const MENU_RECENT_HEADER: &str = "recent-header";
const MENU_RECENT_EMPTY: &str = "recent-empty";
/// Prefixes for recent recording items, followed by the id used by the action.
const RECENT_SUBMENU: &str = "recent:";
const RECENT_COPY: &str = "recent-copy:";
const RECENT_OPEN: &str = "recent-open:";
const RECENT_RETRY: &str = "recent-retry:";
const RECENT_SHOW: &str = "recent-show:";

/// The current menu and items that change with the state.
struct MenuHandles {
    locale: Locale,
    status: MenuItem<Wry>,
    toggle: MenuItem<Wry>,
    /// The question currently shown in the menu.
    ask: Option<AppKey>,
    /// The forgotten-recording question is shown in the menu.
    guard: bool,
    /// The menu has the Add marker item (only while recording).
    recording: bool,
    /// The menu has the Split recording item and, when `split` is set, its question.
    meeting: Option<SplitLines>,
    /// The shortcuts shown as accelerators.
    shortcuts: Shortcuts,
    /// The current menu's Recent section (`None`: hidden). Rebuilding closes the menu in
    /// AppIndicator, so rebuild only when it changes.
    recent: Option<TraySection>,
    /// The dictation items (`None`: dictation is off).
    dictation: Option<DictationLines>,
}

/// What the tray shows now beside its menu, so each part is only replaced when it changes: a new
/// icon writes a PNG on Linux.
#[derive(Default)]
struct Drawn {
    icon: Option<TrayIconState>,
    title: Option<Option<String>>,
    tooltip: Option<String>,
    /// The state [`apply`] last read, for [`tick`] to draw over.
    view: Option<StatusView>,
}

struct TrayHandles {
    tray: TrayIcon<Wry>,
    menu: Mutex<MenuHandles>,
    drawn: Mutex<Drawn>,
}

/// The tray is running: it provides the visible indicator required for automatic recording.
pub fn is_visible(app: &AppHandle) -> bool {
    app.try_state::<TrayHandles>().is_some()
}

/// A tray menu line.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum MenuLine {
    Item {
        id: String,
        label: String,
        enabled: bool,
        /// The combination shown beside the item (the global shortcut for the same action).
        accelerator: Option<String>,
    },
    /// A submenu: a recent recording with its actions.
    Submenu {
        id: String,
        label: String,
        items: Vec<MenuLine>,
    },
    Separator,
}

fn item(id: impl Into<String>, label: impl Into<String>, accelerator: Option<&str>) -> MenuLine {
    MenuLine::Item {
        id: id.into(),
        label: label.into(),
        enabled: true,
        accelerator: accelerator.map(str::to_string),
    }
}

fn disabled(id: &str, label: impl Into<String>) -> MenuLine {
    MenuLine::Item {
        id: id.into(),
        label: label.into(),
        enabled: false,
        accelerator: None,
    }
}

/// The Recent section: a disabled header and a line per recording. With actions, the line is a
/// submenu (Copy summary, Open on web, Try now); without actions (recording, awaiting upload),
/// it is an item that opens the window.
fn recent_lines(section: &TraySection, locale: Locale) -> Vec<MenuLine> {
    let texts = locale.texts();
    let mut lines = vec![disabled(MENU_RECENT_HEADER, section.header.clone())];
    if section.entries.is_empty() {
        lines.push(disabled(MENU_RECENT_EMPTY, texts.recent_empty));
    }
    for entry in &section.entries {
        if entry.actions.is_empty() {
            lines.push(item(
                format!("{RECENT_SHOW}{}", entry.key),
                entry.label.clone(),
                None,
            ));
            continue;
        }
        let items = entry
            .actions
            .iter()
            .map(|action| match action {
                TrayAction::CopySummary(id) => {
                    item(format!("{RECENT_COPY}{id}"), texts.copy_summary, None)
                }
                TrayAction::OpenWeb(id) => item(format!("{RECENT_OPEN}{id}"), texts.open_web, None),
                TrayAction::Retry(id) => item(format!("{RECENT_RETRY}{id}"), texts.retry, None),
            })
            .collect();
        lines.push(MenuLine::Submenu {
            id: format!("{RECENT_SUBMENU}{}", entry.key),
            label: entry.label.clone(),
            items,
        });
    }
    lines
}

/// What the menu shows of splitting while a meeting is recorded.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub struct SplitLines {
    /// "Split the recording?" awaits an answer: Split and Keep go below the status.
    pub asking: bool,
}

/// What the menu shows of dictation while it is on: the window item, during a dictation Cancel,
/// and, while an undelivered clip is kept, "Retry the last dictation". Only `active` is kept, not
/// the phase, so a dictation rebuilds the menu once on the way in and once on the way out.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct DictationLines {
    /// A dictation is recording or being worked on.
    pub active: bool,
    /// A clip that was not delivered waits in memory to be sent again.
    pub retry: bool,
}

/// Menu lines, as in the DS "Tray menu" frame: status line, record, new voice note,
/// marker (only while recording), import, Recent section (when enabled), open eclume, open the
/// web library and quit. The detected meeting question adds two items just below the status, and
/// so does the forgotten-recording question (`guard`: Keep recording, Stop now) and the meeting
/// change question (`meeting` asking: Split, Keep). A meeting recording (`meeting`) adds Split
/// recording below the marker. With dictation on, the dictation window item (and Cancel, during a
/// dictation) follow Import. Recent stays below the actions to avoid moving Start recording.
#[allow(clippy::too_many_arguments)]
pub fn menu_lines(
    ask: Option<AppKey>,
    recording: bool,
    guard: bool,
    meeting: Option<SplitLines>,
    shortcuts: &Shortcuts,
    recent: Option<&TraySection>,
    locale: Locale,
    dictation: Option<&DictationLines>,
) -> Vec<MenuLine> {
    let texts = locale.texts();
    let mut lines = vec![MenuLine::Item {
        id: MENU_STATUS.into(),
        label: AppStatus::Idle.label(locale).into(),
        enabled: false,
        accelerator: None,
    }];
    if let Some(key) = ask {
        lines.push(MenuLine::Separator);
        lines.push(item(
            MENU_ASK_RECORD,
            fill(texts.ask_record, &[("app", locale.app_label(key))]),
            None,
        ));
        lines.push(item(MENU_ASK_IGNORE, texts.ignore, None));
    }
    if guard && recording {
        lines.push(MenuLine::Separator);
        lines.push(item(MENU_GUARD_KEEP, texts.guard_keep, None));
        lines.push(item(MENU_GUARD_STOP, texts.guard_stop, None));
    }
    if recording && meeting.is_some_and(|m| m.asking) {
        lines.push(MenuLine::Separator);
        lines.push(item(MENU_SPLIT_DO, texts.split_do, None));
        lines.push(item(MENU_SPLIT_KEEP, texts.split_keep, None));
    }
    lines.push(MenuLine::Separator);
    let status = if recording {
        AppStatus::Recording
    } else {
        AppStatus::Idle
    };
    lines.push(item(
        MENU_TOGGLE,
        toggle_label(status, locale),
        Some(&shortcuts.record),
    ));
    lines.push(item(MENU_NOTE, texts.new_note, Some(&shortcuts.note)));
    if recording {
        lines.push(item(MENU_MARKER, texts.add_marker, Some(&shortcuts.marker)));
        if meeting.is_some() {
            lines.push(item(
                MENU_SPLIT,
                texts.split_recording,
                Some(&shortcuts.split),
            ));
        }
    }
    lines.push(item(MENU_IMPORT, texts.import_file, None));
    if let Some(dictation) = dictation {
        lines.push(MenuLine::Separator);
        lines.push(item(
            MENU_DICTATION_WINDOW,
            texts.dictation_open_window,
            None,
        ));
        if dictation.active {
            lines.push(item(MENU_DICTATION_CANCEL, texts.dictation_cancel, None));
        } else if dictation.retry {
            lines.push(item(MENU_DICTATION_RETRY, texts.dictation_retry_last, None));
        }
    }
    if let Some(section) = recent {
        lines.push(MenuLine::Separator);
        lines.extend(recent_lines(section, locale));
    }
    lines.push(MenuLine::Separator);
    lines.push(item(MENU_SHOW, texts.show_app, None));
    lines.push(item(MENU_OPEN_WEB, texts.open_library, None));
    lines.push(MenuLine::Separator);
    lines.push(item(MENU_QUIT, texts.quit, Some("CmdOrCtrl+Q")));
    lines
}

/// The native submenu for a `Submenu` line, with its children.
fn submenu(
    app: &AppHandle,
    id: &str,
    label: &str,
    items: &[MenuLine],
) -> tauri::Result<Submenu<Wry>> {
    let menu = Submenu::with_id(app, id, label, true)?;
    for line in items {
        match line {
            MenuLine::Separator => menu.append(&PredefinedMenuItem::separator(app)?)?,
            MenuLine::Item {
                id,
                label,
                enabled,
                accelerator,
            } => menu.append(&MenuItem::with_id(
                app,
                id.as_str(),
                label,
                *enabled,
                accelerator.as_deref(),
            )?)?,
            MenuLine::Submenu { id, label, items } => {
                menu.append(&submenu(app, id, label, items)?)?;
            }
        }
    }
    Ok(menu)
}

#[allow(clippy::too_many_arguments)]
fn build_menu(
    app: &AppHandle,
    ask: Option<AppKey>,
    recording: bool,
    guard: bool,
    meeting: Option<SplitLines>,
    shortcuts: &Shortcuts,
    recent: Option<TraySection>,
    locale: Locale,
    dictation: Option<DictationLines>,
) -> tauri::Result<(Menu<Wry>, MenuHandles)> {
    let menu = Menu::new(app)?;
    let mut status = None;
    let mut toggle = None;
    for line in menu_lines(
        ask,
        recording,
        guard,
        meeting,
        shortcuts,
        recent.as_ref(),
        locale,
        dictation.as_ref(),
    ) {
        match line {
            MenuLine::Separator => menu.append(&PredefinedMenuItem::separator(app)?)?,
            MenuLine::Submenu { id, label, items } => {
                menu.append(&submenu(app, &id, &label, &items)?)?;
            }
            MenuLine::Item {
                id,
                label,
                enabled,
                accelerator,
            } => {
                let entry =
                    MenuItem::with_id(app, id.as_str(), label, enabled, accelerator.as_deref())?;
                menu.append(&entry)?;
                match id.as_str() {
                    MENU_STATUS => status = Some(entry),
                    MENU_TOGGLE => toggle = Some(entry),
                    _ => {}
                }
            }
        }
    }
    Ok((
        menu,
        MenuHandles {
            locale,
            status: status.expect("the menu always has a status line"),
            toggle: toggle.expect("the menu always has record"),
            ask,
            guard,
            recording,
            meeting,
            shortcuts: shortcuts.clone(),
            recent,
            dictation,
        },
    ))
}

/// Create the tray icon and menu.
pub fn build(app: &AppHandle) -> tauri::Result<()> {
    let shortcuts = app.state::<AppState>().shortcuts().unwrap_or_default();
    let locale = app.state::<AppState>().locale().unwrap_or(Locale::En);
    let (menu, handles) = build_menu(
        app,
        None,
        false,
        false,
        None,
        &shortcuts,
        None,
        locale,
        dictation_lines(app),
    )?;
    let tray = TrayIconBuilder::with_id(TRAY_ID)
        .icon(icon(TrayIconState::Idle)?)
        .tooltip(crate::APP_NAME)
        .menu(&menu)
        .show_menu_on_left_click(true)
        .on_menu_event(on_menu_event)
        .build(app)?;

    app.manage(TrayHandles {
        tray,
        menu: Mutex::new(handles),
        drawn: Mutex::default(),
    });
    refresh(app);
    spawn_note_clock(app.clone());
    Ok(())
}

/// During a voice note, update the tray time every second (variant A: nothing else opens).
/// Request via `refresh`, which dispatches to the main thread.
fn spawn_note_clock(app: AppHandle) {
    let mut backoff = crate::supervise::Backoff::default();
    std::thread::spawn(move || loop {
        std::thread::sleep(Duration::from_secs(1));
        crate::supervise::pass(&mut backoff, "voice note clock", || {
            let in_note = app
                .state::<AppState>()
                .view()
                .is_ok_and(|view| view.recording_kind == Some(Kind::Note));
            if in_note {
                refresh(&app);
            }
        });
    });
}

fn now_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| i64::try_from(d.as_millis()).unwrap_or(i64::MAX))
}

fn on_menu_event(app: &AppHandle, event: MenuEvent) {
    match event.id().as_ref() {
        MENU_TOGGLE => crate::spawn_toggle_recording(app),
        MENU_NOTE => {
            // Opening the microphone can take seconds: keep it off the UI thread.
            let app = app.clone();
            std::thread::spawn(move || {
                let _ = crate::toggle_note(&app);
            });
        }
        MENU_MARKER => crate::add_marker(app),
        MENU_IMPORT => crate::import::pick_from_tray(app),
        MENU_ASK_RECORD => crate::auto::answer(app, true),
        MENU_ASK_IGNORE => crate::auto::answer(app, false),
        MENU_GUARD_KEEP => crate::answer_guard(app, true),
        MENU_GUARD_STOP => crate::answer_guard(app, false),
        MENU_SPLIT => crate::spawn_split_recording(app),
        MENU_SPLIT_DO => crate::answer_split(app, true),
        MENU_SPLIT_KEEP => crate::answer_split(app, false),
        MENU_OPEN_WEB => {
            if let Err(err) = crate::open_web(app, &app.state::<AppState>()) {
                log::error!("{err:#}");
            }
        }
        MENU_SHOW => crate::show_window(app),
        MENU_DICTATION_WINDOW => crate::dictation::open_window(app),
        MENU_DICTATION_CANCEL => crate::dictation::cancel(app),
        MENU_DICTATION_RETRY => crate::dictation::retry(app),
        id if id.starts_with("recent") => on_recent_event(app, id),
        MENU_QUIT => {
            // Closing a recording can take seconds (join, driver, `fsync`): off the UI thread,
            // and exit the app when done.
            let app = app.clone();
            std::thread::spawn(move || {
                let state = app.state::<AppState>();
                if state.status().is_ok_and(|s| s == AppStatus::Recording) {
                    if let Err(err) = state.stop_recording() {
                        log::error!("failed to close recording on exit: {err:#}");
                    }
                }
                app.exit(0);
            });
        }
        _ => {}
    }
}

/// Recent actions. Copy reads the API and Try now changes the queue: keep off the UI thread.
/// The tray has no other feedback, so copying sends a notification.
fn on_recent_event(app: &AppHandle, id: &str) {
    if let Some(remote) = id.strip_prefix(RECENT_COPY) {
        let (app, remote) = (app.clone(), remote.to_string());
        std::thread::spawn(move || {
            let texts = app
                .state::<AppState>()
                .locale()
                .unwrap_or(Locale::En)
                .texts();
            match crate::recent::copy_summary(&app, &remote) {
                Ok(()) => crate::notify::info(texts.summary_copied, texts.summary_clipboard),
                Err(err) => {
                    log::error!("failed to copy summary from tray: {err:#}");
                    crate::notify::info(texts.copy_failed, &format!("{err:#}"));
                }
            }
        });
    } else if let Some(remote) = id.strip_prefix(RECENT_OPEN) {
        if let Err(err) = crate::recent::open_recording(app, remote) {
            log::error!("{err:#}");
        }
    } else if id.starts_with(RECENT_RETRY) {
        let app = app.clone();
        std::thread::spawn(move || {
            if let Err(err) = crate::sync::sync_now(&app) {
                log::error!("{err:#}");
            }
            crate::refresh_ui(&app);
        });
    } else if id.starts_with(RECENT_SHOW) {
        crate::show_window(app);
    }
}

/// Request a tray update, which only runs on the main thread: Tauri setters block until the main
/// thread responds, and a background thread calling them while holding the menu mutex would freeze
/// the app (#83). On the main thread, run at once; from another thread, just enqueue and return.
/// The handler reads the current state, so it never draws an old state.
pub fn refresh(app: &AppHandle) {
    let handle = app.clone();
    if let Err(err) = app.run_on_main_thread(move || apply(&handle)) {
        log::debug!("tray not updated (event loop ended): {err}");
    }
}

/// Draws the level and the time of the dictation that listens, with the state [`apply`] last read:
/// no database, no queue, no menu. Same dispatch rule as [`refresh`].
pub fn tick(app: &AppHandle) {
    let handle = app.clone();
    let drawing = app.run_on_main_thread(move || {
        let Some(handles) = handle.try_state::<TrayHandles>() else {
            return;
        };
        let Ok(mut drawn) = handles.drawn.lock() else {
            return;
        };
        let Some(view) = drawn.view.clone() else {
            return;
        };
        let live = crate::dictation::live(&handle);
        if let Err(err) = draw(&handles.tray, &mut drawn, &view, live, now_ms()) {
            log::error!("failed to draw the dictation level in the tray: {err}");
        }
    });
    if let Err(err) = drawing {
        log::debug!("tray not updated (event loop ended): {err}");
    }
}

/// Replaces the icon, the label and the tooltip, each only when it changes. The label exists on
/// macOS and Linux AppIndicator; on Windows the time only appears in the tooltip.
fn draw(
    tray: &TrayIcon<Wry>,
    drawn: &mut Drawn,
    view: &StatusView,
    live: Live,
    now_ms: i64,
) -> tauri::Result<()> {
    let state = TrayIconState::with_dictation(view, live);
    if drawn.icon != Some(state) {
        tray.set_icon(Some(icon(state)?))?;
        drawn.icon = Some(state);
    }
    let title = title(view, live, now_ms);
    if drawn.title.as_ref() != Some(&title) {
        tray.set_title(title.as_deref())?;
        drawn.title = Some(title);
    }
    let tooltip = tooltip(view, live, now_ms);
    if drawn.tooltip.as_ref() != Some(&tooltip) {
        tray.set_tooltip(Some(&tooltip))?;
        drawn.tooltip = Some(tooltip);
    }
    Ok(())
}

/// The dictation items, or `None` when dictation is off.
fn dictation_lines(app: &AppHandle) -> Option<DictationLines> {
    let config = app.state::<AppState>().dictation_shortcuts().ok()?;
    config.enabled.then(|| DictationLines {
        active: crate::dictation::phase(app) != Phase::Idle,
        retry: crate::dictation::has_kept(app),
    })
}

/// Update the icon, tooltip and menu text from state; replace the menu when the meeting question
/// appears or disappears, or when the Recent section changes. Main thread only: call
/// `refresh`.
fn apply(app: &AppHandle) {
    let Some(handles) = app.try_state::<TrayHandles>() else {
        return;
    };
    let view = match app.state::<AppState>().view() {
        Ok(view) => view,
        Err(err) => {
            log::error!("failed to read state for tray: {err:#}");
            return;
        }
    };
    let Ok(mut menu) = handles.menu.lock() else {
        return;
    };
    let now = now_ms();
    let live = crate::dictation::live(app);
    let dictation = dictation_lines(app);
    let line = dictation_status_line(&view, live, now);
    let ask = view.pending_ask.map(|a| a.app);
    let recording = view.status == AppStatus::Recording;
    let guard = view.pending_guard.is_some();
    let meeting = split_lines(&view);
    let shortcuts = app.state::<AppState>().shortcuts().unwrap_or_default();
    // The same local queue and panel snapshot; on failure, keep the section already in the menu.
    let recent = crate::recent::tray_section(app).unwrap_or_else(|err| {
        log::error!("failed to read recent recordings for tray: {err:#}");
        menu.recent.clone()
    });
    let result = (|| -> tauri::Result<()> {
        if menu.ask != ask
            || menu.guard != guard
            || menu.meeting != meeting
            || menu.recording != recording
            || menu.shortcuts != shortcuts
            || menu.recent != recent
            || menu.locale != view.locale
            || menu.dictation != dictation
        {
            let (next, next_handles) = build_menu(
                app,
                ask,
                recording,
                guard,
                meeting,
                &shortcuts,
                recent,
                view.locale,
                dictation,
            )?;
            handles.tray.set_menu(Some(next))?;
            *menu = next_handles;
        }
        menu.status.set_text(&line)?;
        menu.toggle
            .set_text(toggle_label(view.status, view.locale))?;
        if let Ok(mut drawn) = handles.drawn.lock() {
            draw(&handles.tray, &mut drawn, &view, live, now)?;
            drawn.view = Some(view);
        }
        Ok(())
    })();
    if let Err(err) = result {
        log::error!("failed to update tray: {err}");
    }
}

fn toggle_label(status: AppStatus, locale: Locale) -> &'static str {
    let texts = locale.texts();
    if status == AppStatus::Recording {
        texts.stop_recording
    } else {
        texts.start_recording
    }
}

/// The elapsed time of a recording: "0:42" or "1:02:09".
fn elapsed(ms: i64) -> String {
    let s = ms.max(0) / 1000;
    let (h, m, s) = (s / 3600, (s % 3600) / 60, s % 60);
    if h > 0 {
        format!("{h}:{m:02}:{s:02}")
    } else {
        format!("{m}:{s:02}")
    }
}

/// "Nota 0:42" during a voice note; `None` otherwise.
pub fn note_title(view: &StatusView, now_ms: i64) -> Option<String> {
    if view.status != AppStatus::Recording || view.recording_kind != Some(Kind::Note) {
        return None;
    }
    let started = view.recording_started_at.unwrap_or(now_ms);
    Some(fill(
        view.locale.texts().note_time,
        &[("time", &elapsed(now_ms - started))],
    ))
}

/// The time left is shown in place of the elapsed one from here on, as the indicator does.
const LAST_MS: i64 = 15_000;

/// The time of a dictation that has listened for `listened_ms`: what elapsed ("0:42"), then what is
/// left of the longest clip.
fn dictation_clock(listened_ms: i64) -> String {
    let left = MAX_CLIP.as_millis() as i64 - listened_ms;
    elapsed(if left <= LAST_MS { left } else { listened_ms })
}

/// The time of the dictation in progress, while it listens.
fn dictation_time(live: Live, now_ms: i64) -> Option<String> {
    let since = live
        .listening_since_ms
        .filter(|_| live.phase == Phase::Recording)?;
    Some(dictation_clock(
        now_ms - i64::try_from(since).unwrap_or(now_ms),
    ))
}

/// The label beside the icon. A voice note shows its time and a meeting nothing, as without a
/// dictation; otherwise it is the time of the dictation, or what it waits for.
pub fn title(view: &StatusView, live: Live, now_ms: i64) -> Option<String> {
    if view.status == AppStatus::Recording {
        return note_title(view, now_ms);
    }
    let texts = view.locale.texts();
    match live.phase {
        Phase::Idle => None,
        Phase::Recording => {
            Some(dictation_time(live, now_ms).unwrap_or_else(|| texts.dictation_title.into()))
        }
        Phase::Working => Some(working(live, view.locale).into()),
    }
}

/// What a dictation that no longer listens waits for.
fn working(live: Live, locale: Locale) -> &'static str {
    match live.stage {
        Some(Stage::LoadingModel) => locale.texts().dictation_loading_model,
        _ => locale.texts().dictation_transcribing,
    }
}

/// `line` with what a dictation is doing right after the app's state.
fn with_doing(line: &str, doing: &str) -> String {
    match line.split_once(" · ") {
        Some((state, rest)) => format!("{state} · {doing} · {rest}"),
        None => format!("{line} · {doing}"),
    }
}

/// The status line with what a dictation in progress is doing right after the app's state. It
/// carries no time: it is a menu item, and [`tick`] never touches the menu.
pub fn dictation_status_line(view: &StatusView, live: Live, now_ms: i64) -> String {
    let line = status_line(view, now_ms);
    let texts = view.locale.texts();
    match live.phase {
        Phase::Idle => line,
        Phase::Recording if live.level == Level::Silent => {
            with_doing(&line, texts.dictation_silent)
        }
        Phase::Recording => with_doing(&line, texts.dictation_recording),
        Phase::Working => with_doing(&line, working(live, view.locale)),
    }
}

/// The tooltip: the status line, with the time of a dictation that listens.
fn tooltip(view: &StatusView, live: Live, now_ms: i64) -> String {
    let status = match dictation_time(live, now_ms) {
        Some(time) => {
            let texts = view.locale.texts();
            let doing = if live.level == Level::Silent {
                texts.dictation_silent
            } else {
                texts.dictation_recording
            };
            with_doing(&status_line(view, now_ms), &format!("{doing} {time}"))
        }
        None => dictation_status_line(view, live, now_ms),
    };
    fill(
        view.locale.texts().tooltip,
        &[("app", crate::APP_NAME), ("status", &status)],
    )
}

/// The microphone level as the tray icon shows it.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Level {
    /// Nothing was heard for [`SILENCE_MS`].
    Silent,
    #[default]
    One,
    Two,
    Three,
    Four,
}

/// The level (0 to 1) where steps Two, Three and Four start.
const STEPS: [f32; 3] = [0.25, 0.45, 0.65];
/// How far past the edge of a step the level goes before the icon changes, so a level that stays
/// on an edge does not alternate between two icons.
const STEP_MARGIN: f32 = 0.04;
/// A level under this is no sound, for [`SILENCE_MS`]: the indicator's rule.
const QUIET: f32 = 0.05;
const SILENCE_MS: u64 = 3_000;
/// The tray is drawn at most 4 times a second.
const TICK_MS: u64 = 250;

impl Level {
    /// The step for `level`, coming from this one.
    fn follow(self, level: f32) -> Self {
        let mut step = match self {
            Self::Silent | Self::One => 0,
            Self::Two => 1,
            Self::Three => 2,
            Self::Four => 3,
        };
        while step < STEPS.len() && level >= STEPS[step] + STEP_MARGIN {
            step += 1;
        }
        while step > 0 && level < STEPS[step - 1] - STEP_MARGIN {
            step -= 1;
        }
        [Self::One, Self::Two, Self::Three, Self::Four][step]
    }
}

/// Turns the capture's readings into what the tray draws: at most one change each [`TICK_MS`], and
/// only when the step or the shown time changed. The clock is the caller's.
#[derive(Debug)]
pub struct Meter {
    since_ms: u64,
    last_loud_ms: u64,
    window_ms: u64,
    /// The loudest reading since the last window closed.
    peak: f32,
    shown: Level,
    time: String,
}

impl Meter {
    /// A meter for a dictation that listens since `since_ms`, already drawn at 0:00.
    pub fn new(since_ms: u64) -> Self {
        Self {
            since_ms,
            last_loud_ms: since_ms,
            window_ms: since_ms,
            peak: 0.0,
            shown: Level::default(),
            time: dictation_clock(0),
        }
    }

    /// Takes one reading; the step to draw, when there is something new to draw.
    pub fn feed(&mut self, level: f32, now_ms: u64) -> Option<Level> {
        self.peak = self.peak.max(level);
        if level >= QUIET {
            self.last_loud_ms = now_ms;
        }
        if now_ms.saturating_sub(self.window_ms) < TICK_MS {
            return None;
        }
        self.window_ms = now_ms;
        let peak = std::mem::take(&mut self.peak);
        let next = if now_ms.saturating_sub(self.last_loud_ms) >= SILENCE_MS {
            Level::Silent
        } else {
            self.shown.follow(peak)
        };
        let listened = now_ms.saturating_sub(self.since_ms);
        let time = dictation_clock(i64::try_from(listened).unwrap_or(i64::MAX));
        if next == self.shown && time == self.time {
            return None;
        }
        self.shown = next;
        self.time = time;
        Some(next)
    }
}

/// The menu status line: state, app and recording mode (or voice note time), the
/// forgotten-recording question, the meeting awaiting a response and how many recordings still
/// need to sync.
/// Split lines while a meeting (not a voice note) is recorded.
pub fn split_lines(view: &StatusView) -> Option<SplitLines> {
    (view.status == AppStatus::Recording && view.recording_kind != Some(Kind::Note)).then(|| {
        SplitLines {
            asking: view.pending_split.is_some(),
        }
    })
}

pub fn status_line(view: &StatusView, now_ms: i64) -> String {
    let texts = view.locale.texts();
    let mut parts = vec![view.status.label(view.locale).to_string()];
    if view.mic_lost && view.status == AppStatus::Recording {
        parts.push(texts.no_microphone.into());
    }
    if let Some(title) = note_title(view, now_ms) {
        parts.push(title);
    } else if view.status == AppStatus::Recording {
        match (view.recording_app, view.recording_auto) {
            (Some(app), true) => parts.push(fill(texts.automatic_app, &[("app", app.label)])),
            (Some(app), false) => parts.push(app.label.to_string()),
            (None, true) => parts.push(texts.automatic.into()),
            (None, false) => {}
        }
        match view.marker_count {
            0 => {}
            1 => parts.push(fill(texts.markers_one, &[("count", "1")])),
            n => parts.push(fill(texts.markers_other, &[("count", &n.to_string())])),
        }
        if let Some(question) = &view.pending_guard {
            parts.push(format!("{} {}", texts.guard_title, question.reason));
        }
        if let Some(question) = &view.pending_split {
            parts.push(match &question.title {
                Some(title) => format!("{}: {title}", texts.split_title),
                None => texts.split_title.into(),
            });
        }
    } else if let Some(ask) = view.pending_ask {
        parts.push(fill(texts.meeting_detected, &[("app", ask.label)]));
    }
    match view.counts.unsynced() {
        0 => {}
        1 => parts.push(fill(texts.unsynced_one, &[("count", "1")])),
        n => parts.push(fill(texts.unsynced_other, &[("count", &n.to_string())])),
    }
    parts.join(" · ")
}

/// The state shown by the tray icon: the brand mark, with distinct meeting and voice note icons.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum TrayIconState {
    Idle,
    Meeting,
    Note,
    Syncing,
    /// A dictation that listens, with the microphone level.
    Dictation(Level),
}

impl TrayIconState {
    #[cfg(test)]
    const ALL: [Self; 9] = [
        Self::Idle,
        Self::Meeting,
        Self::Note,
        Self::Syncing,
        Self::Dictation(Level::Silent),
        Self::Dictation(Level::One),
        Self::Dictation(Level::Two),
        Self::Dictation(Level::Three),
        Self::Dictation(Level::Four),
    ];

    fn of(view: &StatusView) -> Self {
        match view.status {
            AppStatus::Idle => Self::Idle,
            AppStatus::Syncing => Self::Syncing,
            AppStatus::Recording if view.recording_kind == Some(Kind::Note) => Self::Note,
            AppStatus::Recording => Self::Meeting,
        }
    }

    /// A dictation shows the level while it listens, the recording icon while the microphone opens
    /// and the syncing one with the server; a meeting or voice note being recorded keeps its own.
    fn with_dictation(view: &StatusView, live: Live) -> Self {
        match live.phase {
            _ if view.status == AppStatus::Recording => Self::of(view),
            Phase::Recording if live.listening_since_ms.is_some() => Self::Dictation(live.level),
            Phase::Recording => Self::Meeting,
            Phase::Working => Self::Syncing,
            Phase::Idle => Self::of(view),
        }
    }
}

/// The PNGs are generated from the brand mark by `desktop/scripts/tray_icons.py`.
fn icon(state: TrayIconState) -> tauri::Result<Image<'static>> {
    Image::from_bytes(match state {
        TrayIconState::Idle => include_bytes!("../icons/tray-idle.png"),
        TrayIconState::Meeting => include_bytes!("../icons/tray-recording.png"),
        TrayIconState::Note => include_bytes!("../icons/tray-note.png"),
        TrayIconState::Syncing => include_bytes!("../icons/tray-syncing.png"),
        TrayIconState::Dictation(Level::Silent) => {
            include_bytes!("../icons/tray-dictation-silent.png")
        }
        TrayIconState::Dictation(Level::One) => include_bytes!("../icons/tray-dictation-1.png"),
        TrayIconState::Dictation(Level::Two) => include_bytes!("../icons/tray-dictation-2.png"),
        TrayIconState::Dictation(Level::Three) => include_bytes!("../icons/tray-dictation-3.png"),
        TrayIconState::Dictation(Level::Four) => include_bytes!("../icons/tray-dictation-4.png"),
    })
}

#[cfg(test)]
mod tests {
    use eclume_recorder::QueueCounts;

    use super::*;
    use crate::state::MeetingView;

    fn view(status: AppStatus, pending: u32) -> StatusView {
        StatusView {
            locale: Locale::PtBr,
            locale_choice: None,
            status,
            recording_id: None,
            recording_started_at: None,
            recording_kind: None,
            note_silence_s: Some(4),
            theme: "system".into(),
            marker_count: 0,
            last_marker: None,
            recording_auto: false,
            recording_app: None,
            meeting: None,
            pending_ask: None,
            counts: QueueCounts {
                pending,
                ..QueueCounts::default()
            },
            web_url: String::new(),
            notice: None,
            sync_notice: None,
            queue_waits: Default::default(),
            updated: None,
            connection: crate::config::Connection::Account,
            account: None,
            mic_lost: false,
            pending_guard: None,
            pending_split: None,
        }
    }

    #[test]
    fn english_tray_text_follows_view_locale() {
        let mut note = view(AppStatus::Recording, 2);
        note.locale = Locale::En;
        note.recording_kind = Some(Kind::Note);
        note.recording_started_at = Some(1_000);
        assert_eq!(
            status_line(&note, 43_500),
            "Recording · Note 0:42 · 2 recordings to sync"
        );
        let lines = menu_lines(
            Some(AppKey::Zoom),
            false,
            false,
            None,
            &Shortcuts::default(),
            None,
            Locale::En,
            None,
        );
        assert_eq!(
            labels(&lines)[..4],
            ["Idle", "—", "Record the meeting in Zoom", "Not now"]
        );
        assert_eq!(
            toggle_label(AppStatus::Recording, Locale::En),
            "Stop recording"
        );
        assert_eq!(toggle_label(AppStatus::Idle, Locale::En), "Start recording");
    }

    #[test]
    fn tray_status_line() {
        assert_eq!(status_line(&view(AppStatus::Idle, 0), 0), "Ocioso");
        assert_eq!(
            status_line(&view(AppStatus::Recording, 1), 0),
            "Gravando · 1 gravação a sincronizar"
        );
        assert_eq!(
            status_line(&view(AppStatus::Syncing, 3), 0),
            "Sincronizando · 3 gravações a sincronizar"
        );
        let mut without_mic = view(AppStatus::Recording, 0);
        without_mic.mic_lost = true;
        assert_eq!(status_line(&without_mic, 0), "Gravando · sem microfone");
        assert_eq!(
            toggle_label(AppStatus::Recording, Locale::PtBr),
            "Parar gravação"
        );
        assert_eq!(
            toggle_label(AppStatus::Idle, Locale::PtBr),
            "Iniciar gravação"
        );
    }

    #[test]
    fn tray_shows_automatic_recording_and_question() {
        let mut auto = view(AppStatus::Recording, 0);
        auto.recording_auto = true;
        auto.recording_app = Some(MeetingView::new(AppKey::Teams, Locale::PtBr));
        assert_eq!(
            status_line(&auto, 0),
            "Gravando · Microsoft Teams (automático)"
        );
        auto.marker_count = 3;
        assert_eq!(
            status_line(&auto, 0),
            "Gravando · Microsoft Teams (automático) · 3 marcadores"
        );
        auto.marker_count = 1;
        assert!(status_line(&auto, 0).ends_with(" · 1 marcador"));
        let mut asking = view(AppStatus::Idle, 2);
        asking.pending_ask = Some(MeetingView::new(AppKey::Zoom, Locale::PtBr));
        assert_eq!(
            status_line(&asking, 0),
            "Ocioso · reunião no Zoom detectada · 2 gravações a sincronizar"
        );
    }

    #[test]
    fn tray_shows_the_guard_question() {
        let mut asking = view(AppStatus::Recording, 0);
        asking.locale = Locale::En;
        asking.pending_guard = Some(crate::state::GuardQuestion {
            condition: eclume_detect::Condition::NoVoice,
            reason: "no voice for 15 min".into(),
            stops_in_ms: 90_000,
        });
        assert_eq!(
            status_line(&asking, 0),
            "Recording · Still recording? no voice for 15 min"
        );
        let lines = menu_lines(
            None,
            true,
            true,
            None,
            &Shortcuts::default(),
            None,
            Locale::En,
            None,
        );
        assert_eq!(
            labels(&lines)[..4],
            ["Idle", "—", "Keep recording", "Stop now"]
        );
        // Without a recording the question never shows.
        assert!(!labels(&menu_lines(
            None,
            false,
            true,
            None,
            &Shortcuts::default(),
            None,
            Locale::En,
            None
        ))
        .contains(&"Keep recording".to_string()));
    }

    #[test]
    fn tray_offers_split_while_recording_a_meeting() {
        let shortcuts = Shortcuts {
            record: "Ctrl+Alt+R".into(),
            note: "Ctrl+Alt+N".into(),
            marker: "Ctrl+Alt+M".into(),
            split: "Ctrl+Alt+S".into(),
        };
        let mut meeting = view(AppStatus::Recording, 0);
        meeting.locale = Locale::En;
        meeting.recording_kind = Some(Kind::Meeting);
        assert_eq!(split_lines(&meeting), Some(SplitLines { asking: false }));
        let lines = menu_lines(
            None,
            true,
            false,
            split_lines(&meeting),
            &shortcuts,
            None,
            Locale::En,
            None,
        );
        assert!(labels(&lines).contains(&"Split recording [Ctrl+Alt+S]".to_string()));

        meeting.pending_split = Some(crate::state::SplitQuestion {
            app: MeetingView::new(AppKey::Teams, Locale::En),
            title: Some("Budget review".into()),
        });
        assert_eq!(
            status_line(&meeting, 0),
            "Recording · Looks like a different meeting: Budget review"
        );
        let asking = menu_lines(
            None,
            true,
            false,
            split_lines(&meeting),
            &shortcuts,
            None,
            Locale::En,
            None,
        );
        assert_eq!(labels(&asking)[..4], ["Idle", "—", "Split", "Keep"]);

        // A voice note, or nothing recording, has no split.
        let mut note = meeting.clone();
        note.recording_kind = Some(Kind::Note);
        assert_eq!(split_lines(&note), None);
        assert_eq!(split_lines(&view(AppStatus::Idle, 0)), None);
        assert!(!labels(&menu_lines(
            None,
            true,
            false,
            None,
            &shortcuts,
            None,
            Locale::En,
            None
        ))
        .iter()
        .any(|label| label.starts_with("Split")));
    }

    #[test]
    fn tray_shows_voice_note_time() {
        let mut note = view(AppStatus::Recording, 0);
        note.recording_kind = Some(Kind::Note);
        note.recording_started_at = Some(1_000);
        note.marker_count = 2;
        assert_eq!(note_title(&note, 43_500).as_deref(), Some("Nota 0:42"));
        assert_eq!(status_line(&note, 43_500), "Gravando · Nota 0:42");
        assert_eq!(
            note_title(&note, 1_000 + 3_723_000).as_deref(),
            Some("Nota 1:02:03")
        );

        let mut meeting = view(AppStatus::Recording, 0);
        meeting.recording_kind = Some(Kind::Meeting);
        meeting.recording_started_at = Some(1_000);
        assert_eq!(note_title(&meeting, 43_500), None);
        assert_eq!(note_title(&view(AppStatus::Idle, 0), 43_500), None);
    }

    fn labels(lines: &[MenuLine]) -> Vec<String> {
        lines
            .iter()
            .map(|line| match line {
                MenuLine::Separator => "—".into(),
                MenuLine::Submenu { label, items, .. } => {
                    format!("{label} ▸ {}", labels(items).join(" | "))
                }
                MenuLine::Item {
                    label, accelerator, ..
                } => match accelerator {
                    Some(keys) => format!("{label} [{keys}]"),
                    None => label.clone(),
                },
            })
            .collect()
    }

    #[test]
    fn tray_menu_matches_ds() {
        let shortcuts = Shortcuts {
            record: "Ctrl+Alt+R".into(),
            note: "Ctrl+Alt+N".into(),
            marker: "Ctrl+Alt+M".into(),
            split: "Ctrl+Alt+S".into(),
        };
        assert_eq!(
            labels(&menu_lines(
                None,
                false,
                false,
                None,
                &shortcuts,
                None,
                Locale::PtBr,
                None
            )),
            [
                "Ocioso",
                "—",
                "Iniciar gravação [Ctrl+Alt+R]",
                "Nova nota [Ctrl+Alt+N]",
                "Importar arquivo…",
                "—",
                "Abrir o eclume",
                "Abrir a biblioteca na web",
                "—",
                "Sair [CmdOrCtrl+Q]",
            ]
        );
        let recording = menu_lines(
            Some(AppKey::Zoom),
            true,
            false,
            None,
            &shortcuts,
            None,
            Locale::PtBr,
            None,
        );
        assert_eq!(
            labels(&recording)[..8],
            [
                "Ocioso",
                "—",
                "Gravar a reunião do Zoom",
                "Agora não",
                "—",
                "Parar gravação [Ctrl+Alt+R]",
                "Nova nota [Ctrl+Alt+N]",
                "Adicionar marcador [Ctrl+Alt+M]",
            ]
        );
        assert_eq!(
            recording[0],
            MenuLine::Item {
                id: MENU_STATUS.into(),
                label: "Ocioso".into(),
                enabled: false,
                accelerator: None
            }
        );
    }

    #[test]
    fn tray_menu_carries_dictation() {
        let shortcuts = Shortcuts {
            record: "Ctrl+Alt+R".into(),
            note: "Ctrl+Alt+N".into(),
            marker: "Ctrl+Alt+M".into(),
            split: "Ctrl+Alt+S".into(),
        };
        let mut dictation = DictationLines {
            active: false,
            retry: false,
        };
        let idle = labels(&menu_lines(
            None,
            false,
            false,
            None,
            &shortcuts,
            None,
            Locale::PtBr,
            Some(&dictation),
        ));
        assert_eq!(
            idle[4..8],
            ["Importar arquivo…", "—", "Abrir a janela de ditado", "—",]
        );
        dictation.active = true;
        let active = labels(&menu_lines(
            None,
            false,
            false,
            None,
            &shortcuts,
            None,
            Locale::En,
            Some(&dictation),
        ));
        assert_eq!(
            active[4..9],
            [
                "Import file…",
                "—",
                "Open the dictation window",
                "Cancel the dictation",
                "—",
            ]
        );
        // A kept clip adds the retry line while nothing is in progress.
        dictation.active = false;
        dictation.retry = true;
        let kept = labels(&menu_lines(
            None,
            false,
            false,
            None,
            &shortcuts,
            None,
            Locale::PtBr,
            Some(&dictation),
        ));
        assert_eq!(
            kept[6..9],
            [
                "Abrir a janela de ditado",
                "Tentar o último ditado de novo",
                "—",
            ]
        );
        // During a dictation the Cancel line stands, the retry one waits.
        dictation.active = true;
        let busy = labels(&menu_lines(
            None,
            false,
            false,
            None,
            &shortcuts,
            None,
            Locale::PtBr,
            Some(&dictation),
        ));
        assert!(!busy.iter().any(|label| label.contains("de novo")));
        let off = labels(&menu_lines(
            None,
            false,
            false,
            None,
            &shortcuts,
            None,
            Locale::PtBr,
            None,
        ));
        assert!(!off.iter().any(|label| label.contains("ditado")));
    }

    /// A dictation that listens since 1 s.
    fn listening(level: Level) -> Live {
        Live {
            phase: Phase::Recording,
            stage: Some(Stage::Listening),
            listening_since_ms: Some(1_000),
            level,
        }
    }

    fn opening() -> Live {
        Live {
            phase: Phase::Recording,
            stage: Some(Stage::Opening),
            ..Live::default()
        }
    }

    fn working_on(stage: Stage) -> Live {
        Live {
            phase: Phase::Working,
            stage: Some(stage),
            ..Live::default()
        }
    }

    #[test]
    fn tray_label_counts_a_dictation_then_what_is_left_of_it() {
        let idle = view(AppStatus::Idle, 0);
        let at = |listened_ms: i64| title(&idle, listening(Level::Two), 1_000 + listened_ms);
        assert_eq!(at(0).as_deref(), Some("0:00"));
        assert_eq!(at(3_999).as_deref(), Some("0:03"));
        assert_eq!(at(4_000).as_deref(), Some("0:04"));
        assert_eq!(at(284_999).as_deref(), Some("4:44"));
        // The last 15 s of the 300 s count down, and never below zero.
        assert_eq!(at(285_000).as_deref(), Some("0:15"));
        assert_eq!(at(298_500).as_deref(), Some("0:01"));
        assert_eq!(at(301_000).as_deref(), Some("0:00"));
    }

    #[test]
    fn tray_label_says_what_a_dictation_waits_for() {
        let mut idle = view(AppStatus::Idle, 0);
        assert_eq!(title(&idle, Live::default(), 0), None);
        for (live, pt, en) in [
            (opening(), "Ditado", "Dictation"),
            (
                working_on(Stage::Transcribing),
                "Transcrevendo…",
                "Transcribing…",
            ),
            (
                working_on(Stage::LoadingModel),
                "Carregando o modelo…",
                "Loading the model…",
            ),
            (
                working_on(Stage::Pasting),
                "Transcrevendo…",
                "Transcribing…",
            ),
        ] {
            idle.locale = Locale::PtBr;
            assert_eq!(title(&idle, live, 0).as_deref(), Some(pt));
            idle.locale = Locale::En;
            assert_eq!(title(&idle, live, 0).as_deref(), Some(en));
        }
    }

    #[test]
    fn a_meeting_and_a_voice_note_keep_their_icon_and_label() {
        let mut recording = view(AppStatus::Recording, 0);
        recording.recording_kind = Some(Kind::Meeting);
        recording.recording_started_at = Some(1_000);
        for live in [
            opening(),
            listening(Level::Four),
            working_on(Stage::Transcribing),
        ] {
            recording.recording_kind = Some(Kind::Meeting);
            assert_eq!(title(&recording, live, 43_500), None);
            assert_eq!(
                TrayIconState::with_dictation(&recording, live),
                TrayIconState::Meeting
            );
            recording.recording_kind = Some(Kind::Note);
            assert_eq!(
                title(&recording, live, 43_500).as_deref(),
                Some("Nota 0:42")
            );
            assert_eq!(
                TrayIconState::with_dictation(&recording, live),
                TrayIconState::Note
            );
        }
    }

    #[test]
    fn tray_status_line_follows_a_dictation_without_its_time() {
        let idle = view(AppStatus::Idle, 0);
        assert_eq!(dictation_status_line(&idle, Live::default(), 0), "Ocioso");
        assert_eq!(
            dictation_status_line(&idle, listening(Level::Two), 43_500),
            "Ocioso · Ditando…"
        );
        assert_eq!(
            dictation_status_line(&idle, listening(Level::Silent), 43_500),
            "Ocioso · Nada ouvido: confira o microfone"
        );
        assert_eq!(
            dictation_status_line(
                &view(AppStatus::Syncing, 2),
                working_on(Stage::LoadingModel),
                0
            ),
            "Sincronizando · Carregando o modelo… · 2 gravações a sincronizar"
        );
    }

    #[test]
    fn tray_tooltip_carries_the_time_of_a_dictation() {
        // Windows has no label beside the icon.
        let waiting = view(AppStatus::Idle, 2);
        let status = |live| tooltip(&waiting, live, 43_500);
        assert!(status(listening(Level::Two))
            .ends_with("— Ocioso · Ditando… 0:42 · 2 gravações a sincronizar"));
        assert!(status(listening(Level::Silent))
            .ends_with("Nada ouvido: confira o microfone 0:42 · 2 gravações a sincronizar"));
        assert!(status(working_on(Stage::Transcribing))
            .ends_with("— Ocioso · Transcrevendo… · 2 gravações a sincronizar"));
        assert!(status(Live::default()).ends_with("— Ocioso · 2 gravações a sincronizar"));
    }

    #[test]
    fn icon_shows_the_level_of_a_dictation() {
        let idle = view(AppStatus::Idle, 0);
        let icon_of = |live| TrayIconState::with_dictation(&idle, live);
        assert_eq!(icon_of(opening()), TrayIconState::Meeting);
        for level in [Level::Silent, Level::One, Level::Four] {
            assert_eq!(icon_of(listening(level)), TrayIconState::Dictation(level));
        }
        assert_eq!(
            icon_of(working_on(Stage::Transcribing)),
            TrayIconState::Syncing
        );
        assert_eq!(icon_of(Live::default()), TrayIconState::Idle);
    }

    #[test]
    fn level_changes_step_only_past_the_margin() {
        assert_eq!(Level::One.follow(0.10), Level::One);
        assert_eq!(Level::One.follow(0.35), Level::Two);
        assert_eq!(Level::One.follow(0.55), Level::Three);
        assert_eq!(Level::One.follow(0.90), Level::Four);
        assert_eq!(Level::Four.follow(0.10), Level::One);
        assert_eq!(Level::Silent.follow(0.55), Level::Three);
        // On the edge of two steps, each keeps itself.
        for level in [0.42, 0.45, 0.48] {
            assert_eq!(Level::Two.follow(level), Level::Two, "{level}");
            assert_eq!(Level::Three.follow(level), Level::Three, "{level}");
        }
    }

    /// Feeds one reading each 20 ms from `from` to `to`; what the meter asked to draw, and when.
    fn feed(
        meter: &mut Meter,
        from: u64,
        to: u64,
        level: impl Fn(u64) -> f32,
    ) -> Vec<(u64, Level)> {
        (from..to)
            .step_by(20)
            .filter_map(|now| meter.feed(level(now), now).map(|step| (now, step)))
            .collect()
    }

    #[test]
    fn meter_draws_at_most_four_times_a_second() {
        let mut meter = Meter::new(1_000);
        // The worst case: the level jumps between the ends from one window to the next.
        let drawn = feed(&mut meter, 1_000, 11_000, |now| {
            ((now + 20) / 260 % 2) as f32
        });
        assert!(drawn.len() > 30, "{drawn:?}");
        for pair in drawn.windows(2) {
            assert!(pair[1].0 - pair[0].0 >= TICK_MS, "{pair:?}");
        }
    }

    #[test]
    fn meter_with_a_steady_level_draws_only_the_seconds() {
        let mut meter = Meter::new(1_000);
        let drawn = feed(&mut meter, 1_000, 6_000, |_| 0.35);
        let steps: Vec<Level> = drawn.iter().map(|(_, step)| *step).collect();
        // Step Two once, then the seconds 0:01 to 0:04.
        assert_eq!(steps, [Level::Two; 5], "{drawn:?}");
    }

    #[test]
    fn meter_shows_the_loudest_of_the_window() {
        let mut meter = Meter::new(0);
        assert_eq!(meter.feed(0.9, 100), None);
        assert_eq!(meter.feed(0.1, 250), Some(Level::Four));
        assert_eq!(meter.feed(0.1, 500), Some(Level::One));
    }

    #[test]
    fn meter_goes_silent_after_three_seconds_and_hears_again() {
        let mut meter = Meter::new(0);
        let quiet = feed(&mut meter, 0, 5_000, |_| 0.04);
        let silent = quiet
            .iter()
            .find(|(_, step)| *step == Level::Silent)
            .expect("the silence is shown");
        assert!((3_000..3_300).contains(&silent.0), "{quiet:?}");
        // One sound is enough to leave it.
        let heard = feed(&mut meter, 5_000, 5_600, |_| 0.35);
        assert_eq!(heard.first().map(|(_, step)| *step), Some(Level::Two));
        // Sounds less than 3 s apart never look like silence.
        let mut meter = Meter::new(0);
        let pauses = feed(&mut meter, 0, 20_000, |now| {
            if now % 2_500 < 100 {
                0.3
            } else {
                0.0
            }
        });
        assert!(pauses.iter().all(|(_, step)| *step != Level::Silent));
    }

    #[test]
    fn tray_menu_with_recent_section() {
        use crate::recent::TrayEntry;

        let shortcuts = Shortcuts {
            record: "Ctrl+Alt+R".into(),
            note: "Ctrl+Alt+N".into(),
            marker: "Ctrl+Alt+M".into(),
            split: "Ctrl+Alt+S".into(),
        };
        let section = TraySection {
            header: "Recentes · 1 precisa de você".into(),
            entries: vec![
                TrayEntry {
                    key: "r1".into(),
                    label: "Reunião X · Resumo pronto".into(),
                    actions: vec![
                        TrayAction::CopySummary("r1".into()),
                        TrayAction::OpenWeb("r1".into()),
                    ],
                },
                TrayEntry {
                    key: "local:l1".into(),
                    label: "Daily · Precisa de você (Falhou o envio)".into(),
                    actions: vec![TrayAction::Retry("l1".into())],
                },
                TrayEntry {
                    key: "local:l2".into(),
                    label: "05/10 14:02 · Gravando".into(),
                    actions: vec![],
                },
            ],
        };
        let lines = menu_lines(
            None,
            false,
            false,
            None,
            &shortcuts,
            Some(&section),
            Locale::PtBr,
            None,
        );
        assert_eq!(
            labels(&lines)[4..11],
            [
                "Importar arquivo…",
                "—",
                "Recentes · 1 precisa de você",
                "Reunião X · Resumo pronto ▸ Copiar resumo | Abrir no web",
                "Daily · Precisa de você (Falhou o envio) ▸ Tentar agora",
                "05/10 14:02 · Gravando",
                "—",
            ]
        );
        // Record stays in place; the header is only text.
        assert_eq!(labels(&lines)[2], "Iniciar gravação [Ctrl+Alt+R]");
        assert_eq!(
            lines[6],
            MenuLine::Item {
                id: MENU_RECENT_HEADER.into(),
                label: "Recentes · 1 precisa de você".into(),
                enabled: false,
                accelerator: None,
            }
        );
        // The ids carry what the action uses, and are unique within the menu.
        let MenuLine::Submenu { id, items, .. } = &lines[7] else {
            panic!("the recording with actions is a submenu");
        };
        assert_eq!(id, "recent:r1");
        let ids: Vec<_> = items
            .iter()
            .filter_map(|line| match line {
                MenuLine::Item { id, .. } => Some(id.as_str()),
                _ => None,
            })
            .collect();
        assert_eq!(ids, ["recent-copy:r1", "recent-open:r1"]);
        let MenuLine::Item { id, .. } = &lines[9] else {
            panic!("the recording without actions is an item");
        };
        assert_eq!(id, "recent-show:local:l2");

        let empty = TraySection {
            header: "Recentes".into(),
            entries: vec![],
        };
        assert_eq!(
            labels(&menu_lines(
                None,
                false,
                false,
                None,
                &shortcuts,
                Some(&empty),
                Locale::PtBr,
                None
            ))[5..8],
            ["—", "Recentes", "Nenhuma gravação recente"]
        );
        // With 0 in the config, the section disappears.
        assert!(!labels(&menu_lines(
            None,
            false,
            false,
            None,
            &shortcuts,
            None,
            Locale::PtBr,
            None
        ))
        .iter()
        .any(|label| label.starts_with("Recentes")));
    }

    #[test]
    fn icon_distinguishes_meeting_from_voice_note() {
        assert_eq!(
            TrayIconState::of(&view(AppStatus::Idle, 0)),
            TrayIconState::Idle
        );
        assert_eq!(
            TrayIconState::of(&view(AppStatus::Syncing, 1)),
            TrayIconState::Syncing
        );
        let mut meeting = view(AppStatus::Recording, 0);
        assert_eq!(TrayIconState::of(&meeting), TrayIconState::Meeting);
        meeting.recording_kind = Some(Kind::Note);
        assert_eq!(TrayIconState::of(&meeting), TrayIconState::Note);
    }

    #[test]
    fn tray_icons_decode() {
        for state in TrayIconState::ALL {
            let image = icon(state).unwrap();
            assert_eq!((image.width(), image.height()), (64, 64));
        }
    }
}
