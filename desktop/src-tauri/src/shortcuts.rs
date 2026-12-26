//! Global shortcuts: record, new voice note, marker and split, registered in Rust through
//! `tauri-plugin-global-shortcut` (the window has no permission for them).
//!
//! On Windows and Linux, use `Ctrl+Alt`: the DS's `Ctrl+Shift` would take everyday shortcuts
//! (`Ctrl+Shift+M` mutes Teams, `Ctrl+Shift+N` opens Chrome incognito and `Ctrl+Shift+R`
//! reloads without cache), and ABNT2 AltGr does not use R, N or M. On macOS, use the DS's `⌘⇧R`
//! and `⌘⇧N`, with the marker on `⌘⇧K`, because `⌘⇧M` mutes Teams on Mac.

use std::collections::BTreeMap;
use std::str::FromStr;

use anyhow::{anyhow, bail, Result};
use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Manager, Wry};
use tauri_plugin_global_shortcut::{GlobalShortcut, GlobalShortcutExt, Shortcut, ShortcutState};

use crate::config::DictationConfig;
use crate::state::AppState;

/// What a global shortcut does.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ShortcutAction {
    /// Start or stop recording.
    Record,
    /// Start a voice note or stop the current one.
    Note,
    /// Mark the current recording time.
    Marker,
    /// Close the current meeting recording and open the next one.
    Split,
}

impl ShortcutAction {
    pub const ALL: [Self; 4] = [Self::Record, Self::Note, Self::Marker, Self::Split];

    pub fn label(self) -> &'static str {
        match self {
            Self::Record => "Iniciar ou parar a gravação",
            Self::Note => "Nova nota",
            Self::Marker => "Adicionar marcador",
            Self::Split => "Dividir a gravação",
        }
    }

    /// The stable shortcut id (for the portal and config).
    pub fn id(self) -> &'static str {
        match self {
            Self::Record => "record",
            Self::Note => "note",
            Self::Marker => "marker",
            Self::Split => "split",
        }
    }

    /// The CLI flag that runs the action in the open instance (`eclume-desktop --nova-nota`),
    /// for system shortcuts where the app cannot register a global shortcut.
    pub fn cli_flag(self) -> &'static str {
        match self {
            Self::Record => "--alternar-gravacao",
            Self::Note => "--nova-nota",
            Self::Marker => "--marcador",
            Self::Split => "--split-recording",
        }
    }
}

/// The action requested on the command line (the first argument is the executable).
pub fn action_from_args<S: AsRef<str>>(args: &[S]) -> Option<ShortcutAction> {
    args.iter().skip(1).find_map(|arg| {
        ShortcutAction::ALL
            .into_iter()
            .find(|action| action.cli_flag() == arg.as_ref())
    })
}

/// What a dictation shortcut does. There is one: hold to talk, or a tap to start and another to
/// stop, and the text is pasted as it came.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum DictationAction {
    Raw,
}

impl DictationAction {
    pub const ALL: [Self; 1] = [Self::Raw];

    /// The stable id (config, portal and GNOME). It is the one from when other shortcuts applied
    /// templates, so a combination the person changed then still holds.
    pub fn id(self) -> &'static str {
        match self {
            Self::Raw => "dictate-raw",
        }
    }

    pub fn from_id(id: &str) -> Option<Self> {
        Self::ALL.into_iter().find(|action| action.id() == id)
    }

    pub fn label(self) -> &'static str {
        match self {
            Self::Raw => "Ditar",
        }
    }

    pub fn default_keys(self) -> &'static str {
        match self {
            Self::Raw => "Ctrl+Alt+1",
        }
    }

    /// The CLI argument a system shortcut runs.
    pub fn cli_args(self) -> &'static str {
        match self {
            Self::Raw => "--dictate-toggle",
        }
    }
}

impl Serialize for DictationAction {
    fn serialize<S: serde::Serializer>(
        &self,
        serializer: S,
    ) -> std::result::Result<S::Ok, S::Error> {
        serializer.serialize_str(self.id())
    }
}

/// The dictation combinations the person changed, by action id; the rest keep the default. An
/// empty map is every default, so a config from before dictation reads fine. An id the app does
/// not have (the template and window shortcuts of 0.13 and before) is dropped on read, never
/// refused: refusing it would lock the settings of whoever had changed one.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(from = "BTreeMap<String, String>", into = "BTreeMap<String, String>")]
pub struct DictationShortcuts(BTreeMap<String, String>);

impl From<BTreeMap<String, String>> for DictationShortcuts {
    fn from(mut combinations: BTreeMap<String, String>) -> Self {
        combinations.retain(|id, _| DictationAction::from_id(id).is_some());
        Self(combinations)
    }
}

impl From<DictationShortcuts> for BTreeMap<String, String> {
    fn from(shortcuts: DictationShortcuts) -> Self {
        shortcuts.0
    }
}

impl DictationShortcuts {
    pub fn get(&self, action: DictationAction) -> &str {
        self.0
            .get(action.id())
            .map_or(action.default_keys(), |keys| keys.trim())
    }

    /// The same shortcuts with each combination trimmed and the defaults left out.
    pub fn normalized(&self) -> Self {
        Self(
            DictationAction::ALL
                .into_iter()
                .filter(|action| self.get(*action) != action.default_keys())
                .map(|action| (action.id().to_string(), self.get(action).to_string()))
                .collect(),
        )
    }

    /// Each combination is valid, and none takes a meeting shortcut.
    pub fn validate(&self, meeting: &Shortcuts) -> Result<()> {
        for action in DictationAction::ALL {
            let shortcut = parse(self.get(action))
                .map_err(|err| anyhow!("atalho de \"{}\": {err}", action.label()))?;
            if let Some(other) = ShortcutAction::ALL
                .into_iter()
                .find(|other| parse(meeting.get(*other)).is_ok_and(|taken| taken == shortcut))
            {
                bail!(
                    "\"{}\" e \"{}\" usam o mesmo atalho",
                    other.label(),
                    action.label()
                );
            }
        }
        Ok(())
    }
}

/// An instruction for dictation, from a shortcut, a system command or the extension.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum DictationEvent {
    /// The key went down: start capturing (hold-to-talk).
    Press,
    /// The key came up: stop and deliver.
    Release,
    /// A shortcut that cannot tell release: start, or stop when already capturing.
    Toggle,
    /// Discard what was captured.
    Cancel,
    /// Send the last clip that was not delivered through the same path again.
    Retry,
    OpenWindow,
}

/// The dictation instruction on the command line (the first argument is the executable):
/// `--dictate-start`, `--dictate-stop`, `--dictate-toggle`, `--dictate-cancel`, `--dictate-retry`
/// and `--dictate-window`. This is the control surface the GNOME Shell extension calls through the
/// single-instance hand-off.
///
/// Start and toggle still take the slot of 0.13 and before (1 to 9, 2 to 9 being templates), and
/// any of them dictates: GNOME Shell keeps the extension it loaded until the next log-in, and that
/// one sends the slot.
pub fn dictation_event_from_args<S: AsRef<str>>(args: &[S]) -> Option<DictationEvent> {
    let mut args = args.iter().skip(1).map(AsRef::as_ref);
    while let Some(arg) = args.next() {
        let known = |slot: Option<&str>| {
            slot.is_none_or(|slot| slot.parse::<u8>().is_ok_and(|slot| (1..=9).contains(&slot)))
        };
        match arg {
            "--dictate-start" => return known(args.next()).then_some(DictationEvent::Press),
            "--dictate-toggle" => return known(args.next()).then_some(DictationEvent::Toggle),
            "--dictate-stop" => return Some(DictationEvent::Release),
            "--dictate-cancel" => return Some(DictationEvent::Cancel),
            "--dictate-retry" => return Some(DictationEvent::Retry),
            "--dictate-window" => return Some(DictationEvent::OpenWindow),
            _ => {}
        }
    }
    None
}

type DictationHandler = Box<dyn Fn(&AppHandle, DictationEvent) + Send + Sync>;

static DICTATION_HANDLER: std::sync::OnceLock<DictationHandler> = std::sync::OnceLock::new();

/// Where the dictation session listens; set once when the app opens.
pub fn set_dictation_handler(handler: impl Fn(&AppHandle, DictationEvent) + Send + Sync + 'static) {
    let _ = DICTATION_HANDLER.set(Box::new(handler));
}

/// Hands an instruction to the dictation session.
pub(crate) fn dispatch_dictation(app: &AppHandle, event: DictationEvent) {
    match DICTATION_HANDLER.get() {
        Some(handler) => handler(app, event),
        None => log::warn!("dictation is not available yet: {event:?}"),
    }
}

/// The dictation key going down or up becomes an instruction.
fn dictation_key(app: &AppHandle, pressed: bool) {
    dispatch_dictation(
        app,
        if pressed {
            DictationEvent::Press
        } else {
            DictationEvent::Release
        },
    );
}

/// The registration of each dictation shortcut, by action id.
pub type DictationRegistrations = BTreeMap<String, Registration>;

/// The shortcut combinations, in `global-hotkey` format (`Ctrl+Alt+R`, `Cmd+Shift+N`). Split is
/// `⌘⇧D` on macOS because `⌘⇧S` is Save As in every app.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct Shortcuts {
    pub record: String,
    pub note: String,
    pub marker: String,
    pub split: String,
}

impl Default for Shortcuts {
    fn default() -> Self {
        let (record, note, marker, split) = if cfg!(target_os = "macos") {
            ("Cmd+Shift+R", "Cmd+Shift+N", "Cmd+Shift+K", "Cmd+Shift+D")
        } else {
            ("Ctrl+Alt+R", "Ctrl+Alt+N", "Ctrl+Alt+M", "Ctrl+Alt+S")
        };
        Self {
            record: record.into(),
            note: note.into(),
            marker: marker.into(),
            split: split.into(),
        }
    }
}

impl Shortcuts {
    pub fn get(&self, action: ShortcutAction) -> &str {
        match action {
            ShortcutAction::Record => &self.record,
            ShortcutAction::Note => &self.note,
            ShortcutAction::Marker => &self.marker,
            ShortcutAction::Split => &self.split,
        }
    }

    /// Each shortcut is a valid combination with a modifier, and none duplicates another.
    pub fn validate(&self) -> Result<()> {
        let mut seen: Vec<(Shortcut, ShortcutAction)> = Vec::new();
        for action in ShortcutAction::ALL {
            let shortcut = parse(self.get(action))
                .map_err(|err| anyhow!("atalho de \"{}\": {err}", action.label()))?;
            if let Some((_, other)) = seen.iter().find(|(s, _)| *s == shortcut) {
                bail!(
                    "\"{}\" e \"{}\" usam o mesmo atalho",
                    other.label(),
                    action.label()
                );
            }
            seen.push((shortcut, action));
        }
        Ok(())
    }
}

/// Parse a combination. Without a modifier, the shortcut would take a key from the whole system.
pub fn parse(text: &str) -> Result<Shortcut> {
    let shortcut = Shortcut::from_str(text.trim())
        .map_err(|err| anyhow!("combinação inválida \"{text}\": {err}"))?;
    if shortcut.mods.is_empty() {
        bail!("\"{text}\" precisa de Ctrl, Alt, Shift ou ⌘");
    }
    Ok(shortcut)
}

/// The result of registering a shortcut.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Registration {
    Registered,
    /// The system refused: another app already uses the combination.
    InUse,
    /// No global shortcuts in this session (the plugin did not start).
    Unavailable,
    /// Wayland without a portal: use the system shortcut, which calls the CLI flag.
    System,
}

impl Registration {
    /// The Audio tab notice; `None` when the shortcut works.
    pub fn label(self) -> Option<&'static str> {
        match self {
            Self::Registered => None,
            Self::InUse => Some("Em uso por outro app"),
            Self::Unavailable => Some("Indisponível nesta sessão"),
            Self::System => Some("Crie o atalho no sistema"),
        }
    }
}

/// How shortcuts reach the app in this session, for the Audio tab.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize)]
#[serde(tag = "mode", rename_all = "snake_case")]
pub enum ShortcutMode {
    /// X11, Windows and macOS: `global-hotkey` listens to the keyboard.
    #[default]
    Global,
    /// Wayland with the `GlobalShortcuts` portal.
    Portal,
    /// Wayland without a portal: the system shortcut calls `eclume-desktop <flag>`; on GNOME,
    /// the app creates these shortcuts itself.
    System {
        gnome: bool,
        commands: Vec<ShortcutCommand>,
        /// The dictation shortcuts' commands; empty while dictation is off.
        dictation_commands: Vec<DictationCommandLine>,
    },
}

/// The command a system shortcut runs for an action.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct ShortcutCommand {
    pub action: ShortcutAction,
    pub command: String,
}

/// The command a system shortcut runs for a dictation action.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct DictationCommandLine {
    pub action: DictationAction,
    pub command: String,
}

/// The registration of each shortcut.
pub type Registrations = BTreeMap<ShortcutAction, Registration>;

/// The combination in the XDG "shortcuts" specification format, requested by the portal as the
/// preferred trigger: `Ctrl+Alt+R` becomes `CTRL+ALT+r`.
pub fn xdg_trigger(text: &str) -> Option<String> {
    let mut parts: Vec<String> = Vec::new();
    for part in text.split('+').map(str::trim) {
        let modifier = match part.to_ascii_lowercase().as_str() {
            "ctrl" | "control" => Some("CTRL"),
            "alt" | "option" => Some("ALT"),
            "shift" => Some("SHIFT"),
            "super" | "cmd" | "command" | "meta" => Some("LOGO"),
            _ => None,
        };
        parts.push(match modifier {
            Some(name) => name.to_string(),
            None if part.chars().count() == 1 => part.to_lowercase(),
            None if part.is_empty() => return None,
            None => part.to_string(),
        });
    }
    Some(parts.join("+"))
}

/// In a Wayland session, `global-hotkey` only hears X11 windows: the shortcut is not system-wide.
fn wayland_session(session_type: Option<&str>, wayland_display: bool, display: bool) -> bool {
    session_type.is_some_and(|t| t.eq_ignore_ascii_case("wayland")) || (wayland_display && !display)
}

pub(crate) fn is_wayland() -> bool {
    cfg!(target_os = "linux")
        && wayland_session(
            std::env::var("XDG_SESSION_TYPE").ok().as_deref(),
            std::env::var_os("WAYLAND_DISPLAY").is_some(),
            std::env::var_os("DISPLAY").is_some(),
        )
}

/// Enable the plugin. A failure (no X server, for example) does not prevent the app from opening:
/// shortcuts become unavailable, and the button and tray still work.
pub fn init(app: &AppHandle) {
    if let Err(err) = app.plugin(tauri_plugin_global_shortcut::Builder::new().build()) {
        log::warn!("global shortcuts unavailable: {err}");
    }
    register(app);
}

/// (Re)register the config shortcuts and save each result in the state.
pub fn register(app: &AppHandle) {
    let state = app.state::<AppState>();
    let shortcuts = match state.shortcuts() {
        Ok(shortcuts) => shortcuts,
        Err(err) => {
            log::error!("{err:#}");
            return;
        }
    };
    let dictation = match state.dictation_shortcuts() {
        Ok(dictation) => dictation,
        Err(err) => {
            log::error!("{err:#}");
            return;
        }
    };
    let wayland = is_wayland();
    let (mode, registrations, dictation_registrations) = if wayland {
        let (mode, registrations, dictation_registrations) = system_mode(&shortcuts, &dictation);
        (mode, registrations, dictation_registrations)
    } else {
        match app.try_state::<GlobalShortcut<Wry>>() {
            Some(_) => {
                let (registrations, dictation_registrations) =
                    register_with_plugin(app, &shortcuts, &dictation);
                (ShortcutMode::Global, registrations, dictation_registrations)
            }
            None => (
                ShortcutMode::Global,
                all(Registration::Unavailable),
                dictation_all(&dictation, Registration::Unavailable),
            ),
        }
    };
    if let Err(err) = state.set_shortcuts_state(mode, registrations) {
        log::error!("{err:#}");
    }
    if let Err(err) = state.set_dictation_registrations(dictation_registrations) {
        log::error!("{err:#}");
    }
    // The portal responds later (and may ask the person to confirm); use system mode until then.
    #[cfg(target_os = "linux")]
    if wayland {
        portal::spawn(app.clone(), shortcuts, dictation);
    }
}

/// System mode: each shortcut works if its GNOME shortcut exists. If eclume shortcuts are already
/// in GNOME, rewrite them with the current combinations and executable.
fn system_mode(
    shortcuts: &Shortcuts,
    dictation: &DictationConfig,
) -> (ShortcutMode, Registrations, DictationRegistrations) {
    let exe = launcher();
    let gnome = gnome::available();
    // With the Shell extension the dictation keys are the extension's (it hears them go up as
    // well as down): a system shortcut on the same key would start a second capture.
    let extension = dictation.enabled && crate::gnome_extension::present();
    let entries = gnome::entries(
        shortcuts,
        (dictation.enabled && !extension).then_some(dictation),
        &exe,
    );
    if gnome && gnome::any_installed() {
        if let Err(err) = gnome::install(&entries) {
            log::warn!("failed to update GNOME shortcuts: {err:#}");
        }
    }
    let state_of = |id: &str| {
        let ok = gnome
            && entries
                .iter()
                .find(|entry| entry.id == id)
                .is_some_and(gnome::installed);
        if ok {
            Registration::Registered
        } else {
            Registration::System
        }
    };
    let registrations = ShortcutAction::ALL
        .into_iter()
        .map(|action| (action, state_of(action.id())))
        .collect();
    let dictation_registrations = if dictation.enabled {
        DictationAction::ALL
            .into_iter()
            .map(|action| {
                let registration = if extension {
                    Registration::Registered
                } else {
                    state_of(action.id())
                };
                (action.id().to_string(), registration)
            })
            .collect()
    } else {
        DictationRegistrations::new()
    };
    let commands = ShortcutAction::ALL
        .into_iter()
        .map(|action| ShortcutCommand {
            action,
            command: command_line(&exe, action),
        })
        .collect();
    let dictation_commands = if dictation.enabled {
        DictationAction::ALL
            .into_iter()
            .map(|action| DictationCommandLine {
                action,
                command: command_with(&exe, action.cli_args()),
            })
            .collect()
    } else {
        Vec::new()
    };
    (
        ShortcutMode::System {
            gnome,
            commands,
            dictation_commands,
        },
        registrations,
        dictation_registrations,
    )
}

/// Create GNOME shortcuts: save the system shortcuts with the config combinations.
pub fn install_system(shortcuts: &Shortcuts) -> Result<()> {
    if !gnome::available() {
        bail!("os atalhos só podem ser criados sozinhos no GNOME; use os comandos da aba");
    }
    gnome::install(&gnome::entries(shortcuts, None, &launcher()))
}

/// Remove the GNOME shortcuts created by eclume.
pub fn remove_system() -> Result<()> {
    gnome::remove()
}

/// The executable called by the system: the AppImage, when the app runs through it.
fn launcher() -> String {
    std::env::var("APPIMAGE")
        .ok()
        .filter(|path| !path.is_empty())
        .or_else(|| {
            std::env::current_exe()
                .ok()
                .map(|path| path.display().to_string())
        })
        .unwrap_or_else(|| "eclume-desktop".into())
}

/// The command line for an action, quoting the executable when needed.
fn command_line(exe: &str, action: ShortcutAction) -> String {
    command_with(exe, action.cli_flag())
}

/// The executable (quoted when needed) followed by the CLI arguments.
fn command_with(exe: &str, args: &str) -> String {
    let safe = exe
        .chars()
        .all(|c| c.is_ascii_alphanumeric() || "/._-+".contains(c));
    let exe = if safe {
        exe.to_string()
    } else {
        format!("'{}'", exe.replace('\'', "'\\''"))
    };
    format!("{exe} {args}")
}

fn all(registration: Registration) -> Registrations {
    ShortcutAction::ALL
        .into_iter()
        .map(|action| (action, registration))
        .collect()
}

fn dictation_all(
    dictation: &DictationConfig,
    registration: Registration,
) -> DictationRegistrations {
    if !dictation.enabled {
        return DictationRegistrations::new();
    }
    DictationAction::ALL
        .into_iter()
        .map(|action| (action.id().to_string(), registration))
        .collect()
}

fn register_with_plugin(
    app: &AppHandle,
    shortcuts: &Shortcuts,
    dictation: &DictationConfig,
) -> (Registrations, DictationRegistrations) {
    let plugin = app.global_shortcut();
    if let Err(err) = plugin.unregister_all() {
        log::warn!("failed to release previous shortcuts: {err}");
    }
    let dictation_registrations: DictationRegistrations = if dictation.enabled {
        DictationAction::ALL
            .into_iter()
            .map(|action| {
                let text = dictation.shortcuts.get(action);
                let registration = match parse(text).and_then(|shortcut| {
                    plugin
                        .on_shortcut(shortcut, move |app, _, event| {
                            dictation_key(app, event.state == ShortcutState::Pressed);
                        })
                        .map_err(|err| anyhow!("{err}"))
                }) {
                    Ok(()) => Registration::Registered,
                    Err(err) => {
                        log::warn!("shortcut {text} not registered: {err:#}");
                        Registration::InUse
                    }
                };
                (action.id().to_string(), registration)
            })
            .collect()
    } else {
        DictationRegistrations::new()
    };
    let registrations = ShortcutAction::ALL
        .into_iter()
        .map(|action| {
            let text = shortcuts.get(action);
            let registration = match parse(text).and_then(|shortcut| {
                plugin
                    .on_shortcut(shortcut, move |app, _, event| {
                        if event.state == ShortcutState::Pressed {
                            run(app, action);
                        }
                    })
                    .map_err(|err| anyhow!("{err}"))
            }) {
                Ok(()) => Registration::Registered,
                Err(err) => {
                    log::warn!("shortcut {text} not registered: {err:#}");
                    Registration::InUse
                }
            };
            (action, registration)
        })
        .collect();
    (registrations, dictation_registrations)
}

pub(crate) fn run(app: &AppHandle, action: ShortcutAction) {
    match action {
        ShortcutAction::Record => crate::spawn_toggle_recording(app),
        ShortcutAction::Note => {
            // Opening the microphone can take seconds: keep it off the event thread.
            let app = app.clone();
            std::thread::spawn(move || {
                let _ = crate::toggle_note(&app);
            });
        }
        ShortcutAction::Marker => crate::add_marker(app),
        ShortcutAction::Split => crate::spawn_split_recording(app),
    }
}

/// GNOME custom shortcuts (`gsettings`), one per action, in eclume-specific paths:
/// creating them again only rewrites them, and removal leaves the person's shortcuts untouched.
mod gnome {
    use std::process::Command;

    use anyhow::{bail, Context, Result};

    use super::{
        command_line, command_with, parse, DictationAction, DictationConfig, ShortcutAction,
        Shortcuts,
    };

    /// One GNOME shortcut: the meeting ones and, with dictation on, the dictation ones.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct Entry {
        pub id: String,
        pub label: String,
        pub keys: String,
        pub command: String,
    }

    pub fn entries(
        shortcuts: &Shortcuts,
        dictation: Option<&DictationConfig>,
        exe: &str,
    ) -> Vec<Entry> {
        let mut entries: Vec<Entry> = ShortcutAction::ALL
            .into_iter()
            .map(|action| Entry {
                id: action.id().to_string(),
                label: action.label().to_string(),
                keys: shortcuts.get(action).to_string(),
                command: command_line(exe, action),
            })
            .collect();
        if let Some(dictation) = dictation {
            entries.extend(DictationAction::ALL.into_iter().map(|action| Entry {
                id: action.id().to_string(),
                label: action.label().to_string(),
                keys: dictation.shortcuts.get(action).to_string(),
                command: command_with(exe, action.cli_args()),
            }));
        }
        entries
    }

    const LIST_SCHEMA: &str = "org.gnome.settings-daemon.plugins.media-keys";
    const LIST_KEY: &str = "custom-keybindings";
    const ITEM_SCHEMA: &str = "org.gnome.settings-daemon.plugins.media-keys.custom-keybinding";
    const BASE: &str = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/";

    fn path(id: &str) -> String {
        format!("{BASE}eclume-{id}/")
    }

    fn item(id: &str) -> String {
        format!("{ITEM_SCHEMA}:{}", path(id))
    }

    fn gsettings(args: &[&str]) -> Result<String> {
        let output = Command::new("gsettings")
            .args(args)
            .output()
            .context("gsettings não encontrado")?;
        if !output.status.success() {
            bail!(
                "gsettings {}: {}",
                args.join(" "),
                String::from_utf8_lossy(&output.stderr).trim()
            );
        }
        Ok(String::from_utf8_lossy(&output.stdout).trim().to_string())
    }

    pub fn is_gnome(current_desktop: Option<&str>) -> bool {
        current_desktop.is_some_and(|desktop| {
            desktop
                .split(':')
                .any(|name| name.eq_ignore_ascii_case("gnome"))
        })
    }

    pub fn available() -> bool {
        cfg!(target_os = "linux")
            && is_gnome(std::env::var("XDG_CURRENT_DESKTOP").ok().as_deref())
            && gsettings(&["get", LIST_SCHEMA, LIST_KEY]).is_ok()
    }

    /// A GVariant string list (`['/a/', '/b/']` or `@as []`).
    pub fn parse_strv(text: &str) -> Vec<String> {
        let text = text.trim().trim_start_matches("@as").trim();
        text.trim_start_matches('[')
            .trim_end_matches(']')
            .split(',')
            .map(|item| item.trim().trim_matches('\'').to_string())
            .filter(|item| !item.is_empty())
            .collect()
    }

    /// A string in GVariant format, enclosed in single quotes.
    pub fn quote(text: &str) -> String {
        format!("'{}'", text.replace('\\', "\\\\").replace('\'', "\\'"))
    }

    pub fn format_strv(items: &[String]) -> String {
        let quoted: Vec<String> = items.iter().map(|item| quote(item)).collect();
        format!("[{}]", quoted.join(", "))
    }

    /// The combination in GTK format stored by GNOME: `Ctrl+Alt+R` becomes `<Control><Alt>r`.
    pub fn accelerator(keys: &str) -> Option<String> {
        parse(keys).ok()?;
        let mut accel = String::new();
        let mut key = None;
        for part in keys.split('+').map(str::trim) {
            match part.to_ascii_lowercase().as_str() {
                "ctrl" | "control" => accel.push_str("<Control>"),
                "alt" | "option" => accel.push_str("<Alt>"),
                "shift" => accel.push_str("<Shift>"),
                "super" | "cmd" | "command" | "meta" => accel.push_str("<Super>"),
                _ if part.chars().count() == 1 => key = Some(part.to_lowercase()),
                _ => key = Some(part.to_string()),
            }
        }
        Some(accel + &key?)
    }

    fn list() -> Result<Vec<String>> {
        Ok(parse_strv(&gsettings(&["get", LIST_SCHEMA, LIST_KEY])?))
    }

    /// The shortcut ids eclume created in GNOME, from their paths (`…/eclume-<id>/`).
    fn ours(paths: &[String]) -> Vec<String> {
        paths
            .iter()
            .filter_map(|p| p.strip_prefix(&format!("{BASE}eclume-")))
            .filter_map(|id| id.strip_suffix('/'))
            .map(str::to_string)
            .collect()
    }

    pub fn any_installed() -> bool {
        list().is_ok_and(|paths| !ours(&paths).is_empty())
    }

    pub fn installed(entry: &Entry) -> bool {
        let Ok(paths) = list() else { return false };
        let get = |key: &str| gsettings(&["get", &item(&entry.id), key]).ok();
        paths.contains(&path(&entry.id))
            && accelerator(&entry.keys).is_some_and(|accel| get("binding") == Some(quote(&accel)))
            && get("command") == Some(quote(&entry.command))
    }

    /// The custom keybinding paths once `entries` are the eclume ones, and the ids of the eclume
    /// ones that go. Every path eclume did not create stays, in its place.
    pub fn merged(current: Vec<String>, entries: &[Entry]) -> (Vec<String>, Vec<String>) {
        let stale: Vec<String> = ours(&current)
            .into_iter()
            .filter(|id| !entries.iter().any(|entry| entry.id == *id))
            .collect();
        let mut paths: Vec<String> = current
            .into_iter()
            .filter(|p| !stale.iter().any(|id| *p == path(id)))
            .collect();
        for entry in entries {
            if !paths.contains(&path(&entry.id)) {
                paths.push(path(&entry.id));
            }
        }
        (paths, stale)
    }

    /// Writes every entry and drops the eclume ones no longer wanted: dictation turned off, or the
    /// shortcuts an older app had.
    pub fn install(entries: &[Entry]) -> Result<()> {
        for entry in entries {
            let accel = accelerator(&entry.keys)
                .with_context(|| format!("\"{}\" não vira atalho do GNOME", entry.keys))?;
            let item = item(&entry.id);
            gsettings(&[
                "set",
                &item,
                "name",
                &quote(&format!("eclume · {}", entry.label)),
            ])?;
            gsettings(&["set", &item, "command", &quote(&entry.command)])?;
            gsettings(&["set", &item, "binding", &quote(&accel)])?;
        }
        let (paths, stale) = merged(list()?, entries);
        gsettings(&["set", LIST_SCHEMA, LIST_KEY, &format_strv(&paths)])?;
        for id in &stale {
            reset(id)?;
        }
        Ok(())
    }

    fn reset(id: &str) -> Result<()> {
        for key in ["name", "command", "binding"] {
            gsettings(&["reset", &item(id), key])?;
        }
        Ok(())
    }

    pub fn remove() -> Result<()> {
        let current = list()?;
        let ids = ours(&current);
        let paths: Vec<String> = current
            .into_iter()
            .filter(|p| !ids.iter().any(|id| *p == path(id)))
            .collect();
        gsettings(&["set", LIST_SCHEMA, LIST_KEY, &format_strv(&paths)])?;
        for id in &ids {
            reset(id)?;
        }
        Ok(())
    }
}

/// Shortcuts through the `org.freedesktop.portal.GlobalShortcuts` portal, in a session that lives
/// while the app listens. Registering again (config changed) replaces the session.
#[cfg(target_os = "linux")]
mod portal {
    use std::sync::Mutex;

    use anyhow::Result;
    use ashpd::desktop::global_shortcuts::{BindShortcutsOptions, GlobalShortcuts, NewShortcut};
    use ashpd::desktop::CreateSessionOptions;
    use futures_util::StreamExt;
    use tauri::{AppHandle, Manager};
    use tokio::sync::oneshot;

    use super::{
        all, dictation_all, dictation_key, run, xdg_trigger, DictationAction, DictationConfig,
        Registration, ShortcutAction, ShortcutMode, Shortcuts,
    };
    use crate::state::AppState;

    /// Stop the current listener: it closes its session before the new one takes over.
    static STOP: Mutex<Option<oneshot::Sender<()>>> = Mutex::new(None);

    pub fn spawn(app: AppHandle, shortcuts: Shortcuts, dictation: DictationConfig) {
        let (stop, stopped) = oneshot::channel();
        let previous = STOP.lock().ok().and_then(|mut slot| slot.replace(stop));
        if let Some(previous) = previous {
            let _ = previous.send(());
        }
        tauri::async_runtime::spawn(async move {
            if let Err(err) = listen(&app, &shortcuts, &dictation, stopped).await {
                log::info!("global shortcuts portal unavailable: {err:#}");
            }
        });
    }

    async fn listen(
        app: &AppHandle,
        shortcuts: &Shortcuts,
        dictation: &DictationConfig,
        mut stopped: oneshot::Receiver<()>,
    ) -> Result<()> {
        let proxy = GlobalShortcuts::new().await?;
        let session = proxy
            .create_session(CreateSessionOptions::default())
            .await?;
        let triggers: Vec<Option<String>> = ShortcutAction::ALL
            .iter()
            .map(|action| xdg_trigger(shortcuts.get(*action)))
            .collect();
        let mut wanted: Vec<NewShortcut> = ShortcutAction::ALL
            .iter()
            .zip(&triggers)
            .map(|(action, trigger)| {
                NewShortcut::new(action.id(), action.label()).preferred_trigger(trigger.as_deref())
            })
            .collect();
        let dictation_actions: &[DictationAction] = if dictation.enabled {
            &DictationAction::ALL
        } else {
            &[]
        };
        wanted.extend(dictation_actions.iter().map(|action| {
            let trigger = xdg_trigger(dictation.shortcuts.get(*action));
            NewShortcut::new(action.id(), action.label()).preferred_trigger(trigger.as_deref())
        }));
        proxy
            .bind_shortcuts(&session, &wanted, None, BindShortcutsOptions::default())
            .await?
            .response()?;
        let mut activated = proxy.receive_activated().await?;
        let mut deactivated = proxy.receive_deactivated().await?;
        let state = app.state::<AppState>();
        state.set_shortcuts_state(ShortcutMode::Portal, all(Registration::Registered))?;
        state.set_dictation_registrations(dictation_all(dictation, Registration::Registered))?;
        crate::refresh_ui(app);
        loop {
            tokio::select! {
                _ = &mut stopped => break,
                event = activated.next() => {
                    let Some(event) = event else { break };
                    if let Some(action) = ShortcutAction::ALL
                        .into_iter()
                        .find(|action| action.id() == event.shortcut_id())
                    {
                        run(app, action);
                    } else if DictationAction::from_id(event.shortcut_id()).is_some() {
                        dictation_key(app, true);
                    }
                }
                event = deactivated.next() => {
                    let Some(event) = event else { break };
                    if DictationAction::from_id(event.shortcut_id()).is_some() {
                        dictation_key(app, false);
                    }
                }
            }
        }
        session.close().await?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use tauri_plugin_global_shortcut::{Code, Modifiers};

    use super::*;

    #[test]
    fn default_shortcuts_per_system() {
        let shortcuts = Shortcuts::default();
        shortcuts.validate().unwrap();
        let record = parse(&shortcuts.record).unwrap();
        let marker = parse(&shortcuts.marker).unwrap();
        assert_eq!(record.key, Code::KeyR);
        assert_eq!(parse(&shortcuts.note).unwrap().key, Code::KeyN);
        let split = parse(&shortcuts.split).unwrap();
        if cfg!(target_os = "macos") {
            assert_eq!(record.mods, Modifiers::SUPER | Modifiers::SHIFT);
            assert_eq!(marker.key, Code::KeyK);
            assert_eq!(split.key, Code::KeyD);
        } else {
            assert_eq!(shortcuts.record, "Ctrl+Alt+R");
            assert_eq!(record.mods, Modifiers::CONTROL | Modifiers::ALT);
            assert_eq!(marker.key, Code::KeyM);
            assert_eq!(split.key, Code::KeyS);
        }
    }

    #[test]
    fn invalid_unmodified_or_duplicate_shortcut_is_rejected() {
        assert!(parse("Ctrl+Alt+").is_err());
        assert!(parse("Ctrl+Banana").is_err());
        assert!(parse("Ctrl+R+Alt").is_err());
        let err = parse("R").unwrap_err();
        assert!(err.to_string().contains("precisa de"), "{err}");
        assert_eq!(parse(" ctrl+shift+f9 ").unwrap().key, Code::F9);

        let shortcuts = Shortcuts {
            marker: "Nada".into(),
            ..Shortcuts::default()
        };
        let err = shortcuts.validate().unwrap_err();
        assert!(err.to_string().contains("Adicionar marcador"), "{err}");

        let shortcuts = Shortcuts {
            note: Shortcuts::default().record.to_lowercase(),
            ..Shortcuts::default()
        };
        let err = shortcuts.validate().unwrap_err();
        assert!(err.to_string().contains("mesmo atalho"), "{err}");
    }

    #[test]
    fn shortcuts_read_partial_config() {
        let shortcuts: Shortcuts = serde_json::from_str(r#"{"note": "Ctrl+Alt+J"}"#).unwrap();
        assert_eq!(shortcuts.note, "Ctrl+Alt+J");
        assert_eq!(shortcuts.record, Shortcuts::default().record);
        // A config from before the split shortcut gets its default.
        assert_eq!(shortcuts.split, Shortcuts::default().split);
    }

    #[test]
    fn registration_becomes_audio_tab_notice() {
        assert_eq!(Registration::Registered.label(), None);
        assert_eq!(Registration::InUse.label(), Some("Em uso por outro app"));
        assert_eq!(
            Registration::Unavailable.label(),
            Some("Indisponível nesta sessão")
        );
        assert_eq!(
            serde_json::to_string(&Registration::InUse).unwrap(),
            "\"in_use\""
        );
    }

    #[test]
    fn gnome_shortcut_in_gtk_and_gvariant_formats() {
        assert_eq!(
            gnome::accelerator("Ctrl+Alt+N").as_deref(),
            Some("<Control><Alt>n")
        );
        assert_eq!(
            gnome::accelerator("Cmd+Shift+F9").as_deref(),
            Some("<Super><Shift>F9")
        );
        assert_eq!(gnome::accelerator("N"), None);
        assert_eq!(gnome::parse_strv("@as []"), Vec::<String>::new());
        let paths = gnome::parse_strv("['/a/custom0/', '/b/eclume-note/']");
        assert_eq!(paths, ["/a/custom0/", "/b/eclume-note/"]);
        assert_eq!(
            gnome::format_strv(&paths),
            "['/a/custom0/', '/b/eclume-note/']"
        );
        assert_eq!(gnome::quote("it's"), r"'it\'s'");
        assert!(gnome::is_gnome(Some("ubuntu:GNOME")));
        assert!(!gnome::is_gnome(Some("KDE")));
        assert!(!gnome::is_gnome(None));
    }

    #[test]
    fn system_command_calls_action_flag() {
        assert_eq!(
            command_line("/usr/bin/eclume-desktop", ShortcutAction::Note),
            "/usr/bin/eclume-desktop --nova-nota"
        );
        assert_eq!(
            command_line("/home/ana/Apps/eclume 0.3.AppImage", ShortcutAction::Record),
            "'/home/ana/Apps/eclume 0.3.AppImage' --alternar-gravacao"
        );
        assert_eq!(
            serde_json::to_value(ShortcutMode::Portal).unwrap(),
            serde_json::json!({ "mode": "portal" })
        );
        assert_eq!(
            Registration::System.label(),
            Some("Crie o atalho no sistema")
        );
    }

    #[test]
    fn portal_trigger_follows_xdg_specification() {
        assert_eq!(xdg_trigger("Ctrl+Alt+R").as_deref(), Some("CTRL+ALT+r"));
        assert_eq!(xdg_trigger("Cmd+Shift+K").as_deref(), Some("LOGO+SHIFT+k"));
        assert_eq!(
            xdg_trigger("ctrl+shift+F9").as_deref(),
            Some("CTRL+SHIFT+F9")
        );
        assert_eq!(xdg_trigger("Ctrl+Alt+"), None);
        let ids: Vec<_> = ShortcutAction::ALL.iter().map(|a| a.id()).collect();
        assert_eq!(ids, ["record", "note", "marker", "split"]);
    }

    #[test]
    fn command_line_flag_becomes_action() {
        assert_eq!(
            action_from_args(&["eclume-desktop", "--nova-nota"]),
            Some(ShortcutAction::Note)
        );
        assert_eq!(
            action_from_args(&["/usr/bin/eclume-desktop", "--x", "--marcador"]),
            Some(ShortcutAction::Marker)
        );
        assert_eq!(
            action_from_args(&["eclume-desktop", "--alternar-gravacao"]),
            Some(ShortcutAction::Record)
        );
        assert_eq!(
            action_from_args(&["eclume-desktop", "--split-recording"]),
            Some(ShortcutAction::Split)
        );
        // The executable never counts; without a known flag, the instance only shows the window.
        assert_eq!(action_from_args(&["--nova-nota"]), None);
        assert_eq!(action_from_args(&["eclume-desktop"]), None);
    }

    #[test]
    fn wayland_session_has_no_global_shortcut() {
        assert!(wayland_session(Some("wayland"), true, true));
        assert!(wayland_session(None, true, false));
        assert!(!wayland_session(Some("x11"), false, true));
        assert!(!wayland_session(None, true, true));
        assert!(!wayland_session(None, false, false));
    }

    #[test]
    fn dictation_has_one_shortcut_with_a_stable_id() {
        assert_eq!(DictationAction::ALL, [DictationAction::Raw]);
        assert_eq!(DictationAction::Raw.id(), "dictate-raw");
        assert_eq!(
            DictationAction::from_id("dictate-raw"),
            Some(DictationAction::Raw)
        );
        for gone in ["dictate-2", "dictate-9", "dictate-window"] {
            assert_eq!(DictationAction::from_id(gone), None, "{gone}");
        }
        assert_eq!(DictationAction::Raw.default_keys(), "Ctrl+Alt+1");
        assert!(parse(DictationAction::Raw.default_keys()).is_ok());
        assert_eq!(
            serde_json::to_string(&DictationAction::Raw).unwrap(),
            "\"dictate-raw\""
        );
    }

    #[test]
    fn dictation_shortcuts_default_validate_and_reject_clashes() {
        let meeting = Shortcuts::default();
        let defaults = DictationShortcuts::default();
        defaults.validate(&meeting).unwrap();
        assert_eq!(defaults.get(DictationAction::Raw), "Ctrl+Alt+1");

        let from_config: DictationShortcuts =
            serde_json::from_str(r#"{"dictate-raw": " Ctrl+Alt+F1 "}"#).unwrap();
        assert_eq!(from_config.get(DictationAction::Raw), "Ctrl+Alt+F1");
        from_config.validate(&meeting).unwrap();
        // A change back to the default is not stored.
        let same: DictationShortcuts =
            serde_json::from_str(r#"{"dictate-raw": " Ctrl+Alt+1 "}"#).unwrap();
        assert_eq!(same.normalized(), DictationShortcuts::default());

        let on_meeting_key: DictationShortcuts =
            serde_json::from_str(&format!(r#"{{"dictate-raw": "{}"}}"#, meeting.record)).unwrap();
        let err = on_meeting_key.validate(&meeting).unwrap_err();
        assert!(err.to_string().contains("Iniciar ou parar"), "{err}");
        assert!(err.to_string().contains("mesmo atalho"), "{err}");

        let bare: DictationShortcuts = serde_json::from_str(r#"{"dictate-raw": "F1"}"#).unwrap();
        assert!(bare.validate(&meeting).is_err());
    }

    #[test]
    fn dictation_shortcuts_an_older_app_had_are_dropped_on_read() {
        let meeting = Shortcuts::default();
        // Even one that repeats another combination, or that no longer parses.
        let old: DictationShortcuts = serde_json::from_str(
            r#"{"dictate-raw": "Ctrl+Alt+F1", "dictate-2": "Ctrl+Alt+F1", "dictate-9": "F9",
                "dictate-window": "Ctrl+Alt+J", "dictate-12": "Ctrl+Alt+Q"}"#,
        )
        .unwrap();
        old.validate(&meeting).unwrap();
        assert_eq!(old.get(DictationAction::Raw), "Ctrl+Alt+F1");
        assert_eq!(
            serde_json::to_string(&old).unwrap(),
            r#"{"dictate-raw":"Ctrl+Alt+F1"}"#
        );
    }

    #[test]
    fn dictation_command_line_is_the_control_surface_for_the_extension() {
        let event = |args: &[&str]| {
            let args: Vec<&str> = std::iter::once("eclume-desktop")
                .chain(args.iter().copied())
                .collect();
            dictation_event_from_args(&args)
        };
        assert_eq!(event(&["--dictate-start"]), Some(DictationEvent::Press));
        assert_eq!(event(&["--dictate-toggle"]), Some(DictationEvent::Toggle));
        // The extension of 0.13 and before, still loaded until the next log-in, sends a slot.
        for slot in ["1", "2", "5", "9"] {
            assert_eq!(
                event(&["--dictate-start", slot]),
                Some(DictationEvent::Press),
                "{slot}"
            );
            assert_eq!(
                event(&["--dictate-toggle", slot]),
                Some(DictationEvent::Toggle),
                "{slot}"
            );
        }
        assert_eq!(event(&["--dictate-stop"]), Some(DictationEvent::Release));
        assert_eq!(event(&["--dictate-cancel"]), Some(DictationEvent::Cancel));
        assert_eq!(event(&["--dictate-retry"]), Some(DictationEvent::Retry));
        assert_eq!(
            event(&["--dictate-window"]),
            Some(DictationEvent::OpenWindow)
        );
        // A slot that never existed is ignored, never guessed.
        for slot in ["0", "10", "x"] {
            assert_eq!(event(&["--dictate-start", slot]), None, "{slot}");
        }
        // The executable never counts, and a meeting flag is not a dictation instruction.
        assert_eq!(dictation_event_from_args(&["--dictate-stop"]), None);
        assert_eq!(event(&["--nova-nota"]), None);
        assert_eq!(
            action_from_args(&["eclume-desktop", "--dictate-stop"]),
            None
        );
    }

    #[test]
    fn gnome_entries_carry_dictation_only_when_it_is_on() {
        let meeting = Shortcuts::default();
        let off = gnome::entries(&meeting, None, "/usr/bin/eclume-desktop");
        assert_eq!(off.len(), 4);
        let dictation = DictationConfig::default();
        let on = gnome::entries(&meeting, Some(&dictation), "/usr/bin/eclume-desktop");
        assert_eq!(on.len(), 5);
        let raw = on.iter().find(|entry| entry.id == "dictate-raw").unwrap();
        assert_eq!(raw.command, "/usr/bin/eclume-desktop --dictate-toggle");
        assert_eq!(raw.keys, "Ctrl+Alt+1");
        assert_eq!(
            gnome::accelerator(&raw.keys).as_deref(),
            Some("<Control><Alt>1")
        );
        assert_eq!(
            command_with("/home/ana/Apps/eclume 0.3.AppImage", "--dictate-toggle"),
            "'/home/ana/Apps/eclume 0.3.AppImage' --dictate-toggle"
        );
    }

    #[test]
    fn gnome_drops_the_removed_dictation_shortcuts_and_nobody_elses() {
        const BASE: &str = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/";
        let at = |name: &str| format!("{BASE}{name}/");
        let entries = gnome::entries(
            &Shortcuts::default(),
            Some(&DictationConfig::default()),
            "eclume-desktop",
        );
        let current = [
            "custom0",
            "eclume-record",
            "eclume-dictate-raw",
            "eclume-dictate-2",
            "eclume-dictate-9",
            "eclume-dictate-window",
            "another-app",
        ]
        .map(at)
        .to_vec();
        let (paths, stale) = gnome::merged(current, &entries);
        assert_eq!(stale, ["dictate-2", "dictate-9", "dictate-window"]);
        assert_eq!(
            paths,
            [
                "custom0",
                "eclume-record",
                "eclume-dictate-raw",
                "another-app",
                "eclume-note",
                "eclume-marker",
                "eclume-split",
            ]
            .map(at)
        );
    }
}
