//! The dictation indicator: a small window near the clock that answers, from the first word to the
//! result, whether the microphone hears, for how long, which template applies, what is happening
//! and how it ended (spec 627, epic holetz/eclume#630). It never takes the focus, because the paste
//! key goes to whatever has it.
//!
//! Every decision is a pure function here (where it is available, where it goes, which notices it
//! replaces); the Tauri part only builds the window once, hidden, and shows or hides it on the main
//! thread. The page (`dictation-indicator.html`) listens to the session's own events and hides
//! itself after the result; this side keeps a safety hide so it never stays on screen.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, MutexGuard, PoisonError};
use std::time::Duration;

use tauri::{AppHandle, Manager, WebviewWindow};

use crate::dictation::{self, Phase};
use crate::gnome_extension;
use crate::shortcuts;
use crate::state::AppState;

/// The window's Tauri label: the level events go to it (`dictation.rs`).
pub const LABEL: &str = "dictation-indicator";
/// The window's title, the only contract with the GNOME Shell extension (epic #630).
pub const TITLE: &str = "eclume · ditado · indicador";
const PAGE: &str = "dictation-indicator.html";
const WIDTH: f64 = 320.0;
const HEIGHT: f64 = 64.0;
/// The extension interface that places the indicator and gives the focus back (#626).
const MIN_EXTENSION_VERSION: u32 = 3;
/// Logical pixels under the GNOME top bar, as the extension's `INDICATOR_GAP`.
const GNOME_GAP: f64 = 8.0;
/// Logical pixels from the screen corner elsewhere.
const MARGIN: f64 = 12.0;
/// After the session goes idle, the longest the indicator stays even if its page never hid it.
const SAFETY_HIDE: Duration = Duration::from_secs(8);

/// The desktop session, as far as the indicator cares.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Session {
    Windows,
    MacOs,
    X11 { gnome: bool },
    Wayland { gnome: bool },
}

/// Where the indicator is safe: where the app controls its focus, and on GNOME Wayland only with
/// the extension that places it and gives the focus back. On any other Wayland it could take the
/// focus and swallow the paste, so it stays off there (the tray and notices remain).
fn available(session: Session, extension_version: Option<u32>) -> bool {
    match session {
        Session::Windows | Session::MacOs | Session::X11 { .. } => true,
        Session::Wayland { gnome } => {
            gnome && extension_version.is_some_and(|version| version >= MIN_EXTENSION_VERSION)
        }
    }
}

/// Near the clock: under the GNOME top bar, above the Windows taskbar clock, top right elsewhere.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Placement {
    UnderTopBar,
    BottomRight,
    TopRight,
}

fn placement(session: Session) -> Placement {
    match session {
        Session::Windows => Placement::BottomRight,
        Session::X11 { gnome: true } | Session::Wayland { gnome: true } => Placement::UnderTopBar,
        _ => Placement::TopRight,
    }
}

/// A monitor's work area (the screen without the panels), in physical pixels.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Area {
    x: i32,
    y: i32,
    width: u32,
    height: u32,
}

/// The window's top-left corner for a `size` (physical pixels) inside `area`.
fn position(placement: Placement, area: Area, size: (u32, u32), scale: f64) -> (i32, i32) {
    let (left, top) = (i64::from(area.x), i64::from(area.y));
    let (width, height) = (i64::from(area.width), i64::from(area.height));
    let (window_width, window_height) = (i64::from(size.0), i64::from(size.1));
    let margin = (MARGIN * scale).round() as i64;
    let right = left + width - window_width - margin;
    let (x, y) = match placement {
        Placement::UnderTopBar => (
            left + (width - window_width) / 2,
            top + (GNOME_GAP * scale).round() as i64,
        ),
        Placement::BottomRight => (right, top + height - window_height - margin),
        Placement::TopRight => (right, top + margin),
    };
    (x as i32, y as i32)
}

/// The notices the session raises.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Notice {
    Start,
    ToggleHint,
    Busy,
    Pasted,
    NoSpeech,
    RewriteFailed,
    Copied,
    Failed,
    NoTemplate,
}

/// Whether a notice still goes to the notification centre. With the indicator shown it replaces
/// the start, busy, pasted, no-speech and rewrite-failed notices; a failure and the copied-only
/// notice still go, because they leave something for the person to do (epic #630).
fn notify_too(notice: Notice, indicator: bool) -> bool {
    !indicator || matches!(notice, Notice::Copied | Notice::Failed | Notice::NoTemplate)
}

fn is_gnome_desktop() -> bool {
    std::env::var("XDG_CURRENT_DESKTOP").is_ok_and(|desktop| {
        desktop
            .split(':')
            .any(|name| name.eq_ignore_ascii_case("gnome"))
    })
}

fn session() -> Session {
    if cfg!(target_os = "windows") {
        Session::Windows
    } else if cfg!(target_os = "macos") {
        Session::MacOs
    } else if shortcuts::is_wayland() {
        Session::Wayland {
            gnome: is_gnome_desktop(),
        }
    } else {
        Session::X11 {
            gnome: is_gnome_desktop(),
        }
    }
}

/// A positive answer from the extension holds for the process; a negative one is asked again,
/// because the Shell may register its bus name after the app starts at log-in.
static EXTENSION_READY: AtomicBool = AtomicBool::new(false);

fn available_now() -> bool {
    let session = session();
    if session != (Session::Wayland { gnome: true }) {
        return available(session, None);
    }
    if EXTENSION_READY.load(Ordering::Relaxed) {
        return true;
    }
    let ready = available(session, gnome_extension::version());
    if ready {
        EXTENSION_READY.store(true, Ordering::Relaxed);
    }
    ready
}

fn wanted(app: &AppHandle) -> bool {
    app.state::<AppState>()
        .dictation_shortcuts()
        .is_ok_and(|config| config.enabled && config.indicator)
        && available_now()
}

#[derive(Debug)]
struct Inner {
    /// The current (or last) dictation uses the indicator; its notices are chosen by it.
    active: bool,
    /// The next status out of idle starts a dictation, which decides `active` again.
    undecided: bool,
    /// Bumped at every show, so a safety hide from an earlier dictation does nothing.
    generation: u64,
    /// The window could not be built; a web view that fails does so again until the app restarts.
    unbuildable: bool,
}

impl Default for Inner {
    fn default() -> Self {
        Self {
            active: false,
            undecided: true,
            generation: 0,
            unbuildable: false,
        }
    }
}

impl Inner {
    /// The first status out of idle decides the dictation; returns whether to show the indicator.
    fn begin(&mut self, wanted: bool) -> bool {
        self.undecided = false;
        self.active = wanted && !self.unbuildable;
        if self.active {
            self.generation += 1;
        }
        self.active
    }

    /// The window could not be built: this dictation and the later ones go back to the notices.
    fn window_failed(&mut self) {
        self.unbuildable = true;
        self.active = false;
    }
}

/// The indicator's state, managed by the app.
#[derive(Default)]
pub struct Indicator {
    inner: Mutex<Inner>,
    /// Two threads (start-up and a first dictation) never build the window twice.
    building: Mutex<()>,
}

fn locked<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

/// Registers the state and, when the indicator will be used, builds its window hidden now, so the
/// first dictation does not wait for the web view to start.
pub fn init(app: &AppHandle) {
    app.manage(Indicator::default());
    let app = app.clone();
    std::thread::spawn(move || {
        if wanted(&app) {
            window(&app);
        }
    });
}

/// Whether the current (or last) dictation is shown on the indicator.
fn active(app: &AppHandle) -> bool {
    app.try_state::<Indicator>()
        .is_some_and(|indicator| locked(&indicator.inner).active)
}

/// Whether the session should still raise `notice` as a desktop notification.
pub fn notifies(app: &AppHandle, notice: Notice) -> bool {
    notify_too(notice, active(app))
}

/// Follows the session: the first status out of idle shows the indicator (when it is wanted), and
/// idle arms the safety hide. Called on every status change.
pub fn follow(app: &AppHandle, phase: Phase) {
    let Some(indicator) = app.try_state::<Indicator>() else {
        return;
    };
    if phase == Phase::Idle {
        let generation = {
            let mut inner = locked(&indicator.inner);
            inner.undecided = true;
            inner.active.then_some(inner.generation)
        };
        if let Some(generation) = generation {
            safety_hide(app, generation);
        }
        return;
    }
    if !locked(&indicator.inner).undecided {
        return;
    }
    // Decided outside the lock: it reads the settings and may ask the GNOME extension.
    let want = wanted(app);
    let shown = locked(&indicator.inner).begin(want);
    if shown {
        show(app);
    }
}

fn safety_hide(app: &AppHandle, generation: u64) {
    let app = app.clone();
    std::thread::spawn(move || {
        std::thread::sleep(SAFETY_HIDE);
        let current = app
            .try_state::<Indicator>()
            .is_some_and(|indicator| locked(&indicator.inner).generation == generation);
        if current && dictation::phase(&app) == Phase::Idle {
            hide(&app);
        }
    });
}

/// The window, built hidden the first time. Called off the main thread.
fn window(app: &AppHandle) -> Option<WebviewWindow> {
    let indicator = app.try_state::<Indicator>()?;
    let _building = locked(&indicator.building);
    if let Some(window) = app.get_webview_window(LABEL) {
        return Some(window);
    }
    let built = tauri::WebviewWindowBuilder::new(app, LABEL, tauri::WebviewUrl::App(PAGE.into()))
        .title(TITLE)
        .inner_size(WIDTH, HEIGHT)
        .decorations(false)
        .always_on_top(true)
        .visible_on_all_workspaces(true)
        .skip_taskbar(true)
        .shadow(false)
        .resizable(false)
        .focused(false)
        .focusable(false)
        .accept_first_mouse(true)
        .visible(false)
        .build();
    match built {
        Ok(window) => Some(window),
        Err(err) => {
            log::error!("could not build the dictation indicator: {err}");
            locked(&indicator.inner).window_failed();
            None
        }
    }
}

fn show(app: &AppHandle) {
    let app = app.clone();
    std::thread::spawn(move || {
        let Some(window) = window(&app) else {
            return;
        };
        let target = window.clone();
        let placement = placement(session());
        // Geometry and visibility only on the main thread: Xlib calls from another one crash.
        let shown = window.run_on_main_thread(move || {
            place(&target, placement);
            native::show(&target);
        });
        if let Err(err) = shown {
            log::warn!("could not show the dictation indicator: {err}");
        }
    });
}

fn hide(app: &AppHandle) {
    let Some(window) = app.get_webview_window(LABEL) else {
        return;
    };
    let target = window.clone();
    if let Err(err) = window.run_on_main_thread(move || native::hide(&target)) {
        log::warn!("could not hide the dictation indicator: {err}");
    }
}

/// Moves the window near the clock of the primary monitor. GNOME Wayland ignores it: the
/// extension places the window there.
fn place(window: &WebviewWindow, placement: Placement) {
    let Ok(Some(monitor)) = window.primary_monitor() else {
        return;
    };
    let Ok(size) = window.outer_size() else {
        return;
    };
    let work = monitor.work_area();
    let area = Area {
        x: work.position.x,
        y: work.position.y,
        width: work.size.width,
        height: work.size.height,
    };
    let (x, y) = position(
        placement,
        area,
        (size.width, size.height),
        monitor.scale_factor(),
    );
    let _ = window.set_position(tauri::PhysicalPosition::new(x, y));
}

/// Windows: tao's `show()` activates the window after its first show (`SW_SHOW`), which would take
/// the focus from the app being dictated into, so the indicator is shown and hidden by `user32`
/// directly, never through tao (mixing both would desynchronise tao's visibility flag).
#[cfg(target_os = "windows")]
mod native {
    use std::ffi::c_void;

    use tauri::WebviewWindow;

    const SW_HIDE: i32 = 0;
    const SW_SHOWNOACTIVATE: i32 = 4;
    const SWP_NOSIZE: u32 = 0x0001;
    const SWP_NOMOVE: u32 = 0x0002;
    const SWP_NOACTIVATE: u32 = 0x0010;

    #[link(name = "user32")]
    extern "system" {
        fn ShowWindow(hwnd: *mut c_void, command: i32) -> i32;
        fn SetWindowPos(
            hwnd: *mut c_void,
            insert_after: *mut c_void,
            x: i32,
            y: i32,
            width: i32,
            height: i32,
            flags: u32,
        ) -> i32;
    }

    pub fn show(window: &WebviewWindow) {
        let Ok(hwnd) = window.hwnd() else {
            return;
        };
        // `HWND_TOPMOST` is the handle value -1.
        let topmost = std::ptr::without_provenance_mut::<c_void>(usize::MAX);
        // SAFETY: the window's own live handle, on the main thread that owns it.
        unsafe {
            ShowWindow(hwnd.0, SW_SHOWNOACTIVATE);
            SetWindowPos(
                hwnd.0,
                topmost,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
            );
        }
    }

    pub fn hide(window: &WebviewWindow) {
        let Ok(hwnd) = window.hwnd() else {
            return;
        };
        // SAFETY: the window's own live handle, on the main thread that owns it.
        unsafe {
            ShowWindow(hwnd.0, SW_HIDE);
        }
    }
}

/// Elsewhere the builder's `focused(false)` and `focusable(false)` keep the focus where it is (GTK
/// `accept-focus` off on Linux; the plain flags on macOS).
#[cfg(not(target_os = "windows"))]
mod native {
    use tauri::WebviewWindow;

    pub fn show(window: &WebviewWindow) {
        let _ = window.show();
    }

    pub fn hide(window: &WebviewWindow) {
        let _ = window.hide();
    }
}

/// The page hides the indicator once it has shown the result long enough; a new dictation that
/// started meanwhile keeps it.
#[tauri::command]
pub fn dictation_indicator_hide(app: AppHandle) {
    if dictation::phase(&app) == Phase::Idle {
        hide(&app);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn indicator_is_available_where_the_focus_is_safe() {
        assert!(available(Session::Windows, None));
        assert!(available(Session::MacOs, None));
        assert!(available(Session::X11 { gnome: false }, None));
        assert!(available(Session::X11 { gnome: true }, None));
        // GNOME Wayland only with the extension that places it and gives the focus back.
        assert!(available(Session::Wayland { gnome: true }, Some(3)));
        assert!(available(Session::Wayland { gnome: true }, Some(4)));
        assert!(!available(Session::Wayland { gnome: true }, Some(2)));
        assert!(!available(Session::Wayland { gnome: true }, None));
        // Any other Wayland: off, whatever answers.
        assert!(!available(Session::Wayland { gnome: false }, Some(3)));
        assert!(!available(Session::Wayland { gnome: false }, None));
    }

    #[test]
    fn indicator_goes_near_the_clock_of_each_system() {
        assert_eq!(placement(Session::Windows), Placement::BottomRight);
        assert_eq!(
            placement(Session::X11 { gnome: true }),
            Placement::UnderTopBar
        );
        assert_eq!(
            placement(Session::Wayland { gnome: true }),
            Placement::UnderTopBar
        );
        assert_eq!(placement(Session::MacOs), Placement::TopRight);
        assert_eq!(
            placement(Session::X11 { gnome: false }),
            Placement::TopRight
        );
    }

    #[test]
    fn indicator_position_inside_the_work_area() {
        // GNOME 1920 × 1080 with a 32 px top bar: the work area starts under it.
        let gnome = Area {
            x: 0,
            y: 32,
            width: 1920,
            height: 1048,
        };
        assert_eq!(
            position(Placement::UnderTopBar, gnome, (320, 64), 1.0),
            (800, 40)
        );
        // Scale 2: physical pixels, the gap doubles.
        let hidpi = Area {
            x: 0,
            y: 64,
            width: 3840,
            height: 2096,
        };
        assert_eq!(
            position(Placement::UnderTopBar, hidpi, (640, 128), 2.0),
            (1600, 80)
        );
        // Windows 1920 × 1080 with a 48 px taskbar at the bottom.
        let windows = Area {
            x: 0,
            y: 0,
            width: 1920,
            height: 1032,
        };
        assert_eq!(
            position(Placement::BottomRight, windows, (320, 64), 1.0),
            (1588, 956)
        );
        // A secondary primary monitor to the right, top right.
        let right = Area {
            x: 1920,
            y: 25,
            width: 1440,
            height: 875,
        };
        assert_eq!(
            position(Placement::TopRight, right, (320, 64), 1.0),
            (3028, 37)
        );
        // A window wider than the area never wraps around.
        let tiny = Area {
            x: 0,
            y: 0,
            width: 200,
            height: 100,
        };
        assert_eq!(
            position(Placement::UnderTopBar, tiny, (320, 64), 1.0),
            (-60, 8)
        );
    }

    #[test]
    fn indicator_replaces_the_notices_that_leave_nothing_to_do() {
        let all = [
            Notice::Start,
            Notice::ToggleHint,
            Notice::Busy,
            Notice::Pasted,
            Notice::NoSpeech,
            Notice::RewriteFailed,
            Notice::Copied,
            Notice::Failed,
            Notice::NoTemplate,
        ];
        for notice in all {
            assert!(
                notify_too(notice, false),
                "{notice:?} without the indicator"
            );
        }
        let kept: Vec<Notice> = all
            .into_iter()
            .filter(|notice| notify_too(*notice, true))
            .collect();
        assert_eq!(
            kept,
            [Notice::Copied, Notice::Failed, Notice::NoTemplate],
            "with the indicator only what leaves something to do still notifies"
        );
    }

    #[test]
    fn indicator_that_cannot_be_built_gives_the_notices_back() {
        let mut inner = Inner::default();
        assert!(inner.begin(true), "wanted: shown");
        assert!(!notify_too(Notice::Start, inner.active));
        inner.window_failed();
        for notice in [Notice::Start, Notice::Pasted, Notice::NoSpeech] {
            assert!(
                notify_too(notice, inner.active),
                "{notice:?} after a failed build"
            );
        }
        // The next dictation does not wait on the broken web view.
        assert!(!inner.begin(true));
        assert!(notify_too(Notice::Start, inner.active));
        assert!(!Inner::default().begin(false), "not wanted: never shown");
    }

    #[test]
    fn indicator_title_is_the_extension_contract() {
        let source = include_str!("../../gnome-extension/lib/indicator.js");
        assert!(source.contains(&format!("\"{TITLE}\"")));
        // The app's gap on X11 is the extension's on Wayland.
        assert!(source.contains(&format!("INDICATOR_GAP = {GNOME_GAP};")));
    }
}
