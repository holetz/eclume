//! The GNOME Shell extension (`desktop/gnome-extension`), which on GNOME Wayland does what an app
//! cannot: it hears the dictation keys go down and up (calling the single-instance `--dictate-*`
//! hand-off), types the paste key into the focused window and, from interface `Version` 3, places
//! the app's dictation indicator and gives the focus back. It draws nothing of its own. The app's
//! side is small: it asks the extension over the session bus through `gdbus` (already a GNOME
//! dependency, like `gsettings`), and without the extension everything stays as it was.

use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::{Mutex, PoisonError};
use std::time::{Duration, Instant};

use anyhow::{bail, Context, Result};
use eclume_dictation::paste::PasteKey;
use tauri::{AppHandle, Manager};

use crate::integrations::{Action, Line, LineState, Report};
use crate::state::AppState;

/// The interface `Version` this app's extension has.
const INTERFACE_VERSION: u32 = 3;

/// The extension's uuid, its directory name under `/usr/share/gnome-shell/extensions/`.
pub const UUID: &str = "dictation@eclume.holetz.github.io";
const DESTINATION: &str = "io.github.holetz.eclume.Shell";
const OBJECT_PATH: &str = "/io/github/holetz/eclume/Shell";
/// The Shell's own service for extensions: its name and its interface.
const SHELL_EXTENSIONS: &str = "org.gnome.Shell.Extensions";
/// A reply that takes longer than this is a Shell that is not answering.
const CALL_TIMEOUT_SECONDS: &str = "2";
/// How long a program of GNOME may run before it is killed.
const RUN_LIMIT: Duration = Duration::from_secs(5);

/// Whether the session is GNOME on Wayland, the only place the extension exists.
pub fn applies() -> bool {
    cfg!(target_os = "linux")
        && crate::shortcuts::is_wayland()
        && std::env::var("XDG_CURRENT_DESKTOP").is_ok_and(|desktop| is_gnome(&desktop))
}

fn is_gnome(current_desktop: &str) -> bool {
    current_desktop
        .split(':')
        .any(|name| name.eq_ignore_ascii_case("gnome"))
}

fn run(program: &str, args: &[String]) -> Result<String> {
    run_within(program, args, RUN_LIMIT)
}

/// Runs a program that prints little, and kills it when it does not end within `limit`.
fn run_within(program: &str, args: &[String], limit: Duration) -> Result<String> {
    let mut child = Command::new(program)
        .args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .with_context(|| format!("{program} not found"))?;
    let end = Instant::now() + limit;
    while child.try_wait()?.is_none() {
        if Instant::now() >= end {
            let _ = child.kill();
            let _ = child.wait();
            bail!("{program} did not answer within {} s", limit.as_secs());
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    let output = child.wait_with_output()?;
    if !output.status.success() {
        bail!(
            "{program}: {}",
            String::from_utf8_lossy(&output.stderr).trim()
        );
    }
    Ok(String::from_utf8_lossy(&output.stdout).trim().to_string())
}

fn gdbus(args: Vec<String>) -> Result<String> {
    run("gdbus", &args)
}

/// The arguments of `gdbus call` for a method of the extension's interface.
fn call_args(method: &str, argument: &str) -> Vec<String> {
    [
        "call",
        "--session",
        "--timeout",
        CALL_TIMEOUT_SECONDS,
        "--dest",
        DESTINATION,
        "--object-path",
        OBJECT_PATH,
        "--method",
    ]
    .into_iter()
    .map(str::to_string)
    .chain([format!("{DESTINATION}.{method}"), argument.to_string()])
    .collect()
}

/// `(true,)` is the extension saying it sent the key.
fn replied_true(reply: &str) -> bool {
    reply.trim() == "(true,)"
}

/// Whether the extension is loaded in this session: its bus name has an owner.
pub fn present() -> bool {
    applies()
        && gdbus(
            [
                "call",
                "--session",
                "--timeout",
                CALL_TIMEOUT_SECONDS,
                "--dest",
                "org.freedesktop.DBus",
                "--object-path",
                "/org/freedesktop/DBus",
                "--method",
                "org.freedesktop.DBus.NameHasOwner",
                DESTINATION,
            ]
            .map(str::to_string)
            .to_vec(),
        )
        .is_ok_and(|reply| replied_true(&reply))
}

/// Types the paste key into the focused window; `Ok(false)` when the extension declined it.
pub fn paste(key: PasteKey) -> Result<bool> {
    Ok(replied_true(&gdbus(call_args("Paste", key.id()))?))
}

/// The arguments of `gdbus call` reading a property of the extension's interface.
fn property_args(name: &str) -> Vec<String> {
    [
        "call",
        "--session",
        "--timeout",
        CALL_TIMEOUT_SECONDS,
        "--dest",
        DESTINATION,
        "--object-path",
        OBJECT_PATH,
        "--method",
        "org.freedesktop.DBus.Properties.Get",
        DESTINATION,
        name,
    ]
    .map(str::to_string)
    .to_vec()
}

/// `(<uint32 3>,)` is how `gdbus` prints a `u` property; anything else is no version.
fn parse_version(reply: &str) -> Option<u32> {
    let inner = reply.trim().strip_prefix("(<")?.strip_suffix(">,)")?;
    inner
        .strip_prefix("uint32 ")
        .unwrap_or(inner)
        .trim()
        .parse()
        .ok()
}

/// The extension's interface `Version` (3 places the dictation indicator and gives the focus
/// back), or `None` outside GNOME Wayland or when the extension does not answer.
pub fn version() -> Option<u32> {
    if !applies() {
        return None;
    }
    match gdbus(property_args("Version")) {
        Ok(reply) => parse_version(&reply),
        Err(err) => {
            log::debug!("the GNOME extension's version is unknown: {err:#}");
            None
        }
    }
}

/// What the Shell says of the extension.
#[derive(Debug, Clone, PartialEq, Eq)]
enum Shell {
    /// It did not answer.
    Silent,
    /// It does not know it: the files came after the session began.
    NotListed,
    /// It refuses the files it read at log-in, and those here now name this GNOME: an update came
    /// after the session began.
    Outdated,
    /// Its `ExtensionState` and the error it has.
    Listed { state: u32, error: String },
}

/// `ExtensionState` of the Shell: running, and on its way to it.
const ACTIVE: u32 = 1;
const ACTIVATING: u32 = 8;
const ERROR: u32 = 3;
const OUT_OF_DATE: u32 = 4;

/// The value after `'name': <` in the dictionary `gdbus` prints.
fn property<'a>(reply: &'a str, name: &str) -> Option<&'a str> {
    let rest = reply.split_once(&format!("'{name}': <"))?.1;
    rest.split_once('>').map(|(value, _)| value)
}

/// The reply of `GetExtensionInfo`: `({'state': <1.0>, 'error': <''>, …},)`, or an empty dictionary
/// for an extension the Shell does not know.
fn parse_info(reply: &str) -> Shell {
    let state = property(reply, "state")
        .and_then(|value| value.parse::<f64>().ok())
        .map(|value| value as u32);
    match state {
        Some(state) => Shell::Listed {
            state,
            error: property(reply, "error")
                .map(|value| value.trim_matches(['\'', '"']).to_string())
                .unwrap_or_default(),
        },
        None if reply.contains("{}") => Shell::NotListed,
        None => Shell::Silent,
    }
}

/// Calls a method of the Shell's own extension service.
fn shell_call(method: &str, arguments: &[&str]) -> Result<String> {
    let call = [
        "call",
        "--session",
        "--timeout",
        CALL_TIMEOUT_SECONDS,
        "--dest",
        SHELL_EXTENSIONS,
        "--object-path",
        "/org/gnome/Shell/Extensions",
        "--method",
        method,
    ];
    gdbus(
        call.iter()
            .chain(arguments)
            .map(|argument| argument.to_string())
            .collect(),
    )
}

fn shell() -> Shell {
    let method = format!("{SHELL_EXTENSIONS}.GetExtensionInfo");
    let shell = shell_call(&method, &[UUID]).map_or(Shell::Silent, |reply| parse_info(&reply));
    match shell {
        Shell::Listed {
            state: OUT_OF_DATE, ..
        } if files_name_this_gnome() => Shell::Outdated,
        shell => shell,
    }
}

/// Whether the files on the disk name the GNOME that is running, whatever the Shell read at log-in.
fn files_name_this_gnome() -> bool {
    let running = shell_call(
        "org.freedesktop.DBus.Properties.Get",
        &[SHELL_EXTENSIONS, "ShellVersion"],
    );
    let metadata = metadata_file().and_then(|file| std::fs::read_to_string(file).ok());
    match (running, metadata) {
        (Ok(running), Some(metadata)) => names_gnome(&metadata, &running),
        _ => false,
    }
}

/// `shell-version` lists major versions, and `gdbus` prints the running one as `(<'50.1'>,)`.
fn names_gnome(metadata: &str, running: &str) -> bool {
    let version = running.trim_matches(|c: char| !c.is_ascii_alphanumeric());
    let major = version.split('.').next().unwrap_or_default();
    serde_json::from_str::<serde_json::Value>(metadata)
        .ok()
        .and_then(|metadata| {
            let versions = metadata.get("shell-version")?.as_array()?;
            Some(versions.iter().any(|named| named.as_str() == Some(major)))
        })
        .unwrap_or(false)
}

/// The extension's `metadata.json` the Shell takes: the person's own copy wins over the package's.
fn metadata_file() -> Option<PathBuf> {
    let data = std::env::var_os("XDG_DATA_HOME")
        .filter(|dir| !dir.is_empty())
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("HOME").map(|home| PathBuf::from(home).join(".local/share")));
    [data, Some(PathBuf::from("/usr/share"))]
        .into_iter()
        .flatten()
        .map(|base| {
            base.join("gnome-shell/extensions")
                .join(UUID)
                .join("metadata.json")
        })
        .find(|file| file.is_file())
}

/// What the window says of the extension, from what the Shell answers and not from the preference
/// alone: the person may enable it in GNOME itself.
fn state_of(
    enabled: bool,
    files: bool,
    shell: &Shell,
    version: Option<u32>,
    error: Option<String>,
) -> Report {
    let line = |state| Line::new("gnome", state);
    if !files {
        return Report::single(line(LineState::NotFound).note("gnome_not_found"), None);
    }
    let failed = |note, reason: Option<String>, action| {
        let mut failed = line(LineState::Failed).note(note);
        failed.reason = reason.filter(|reason| !reason.is_empty());
        Report::single(failed, Some(action))
    };
    // No preference makes it run on a GNOME it does not support.
    if matches!(
        shell,
        Shell::Listed {
            state: OUT_OF_DATE,
            ..
        }
    ) {
        let action = if enabled {
            Action::TurnOff
        } else {
            Action::TurnOn
        };
        return Report::single(
            line(LineState::Unavailable).note("gnome_version"),
            Some(action),
        );
    }
    let running = matches!(
        shell,
        Shell::Listed {
            state: ACTIVE | ACTIVATING,
            ..
        }
    );
    if !enabled {
        return match (running, error) {
            (true, Some(error)) => failed("gnome_still_on", Some(error), Action::TurnOff),
            (true, None) => Report::single(
                line(LineState::Installed).note("gnome_enabled_outside"),
                Some(Action::TurnOff),
            ),
            (false, _) => Report::single(line(LineState::Off), Some(Action::TurnOn)),
        };
    }
    match shell {
        Shell::Silent => failed("gnome_silent", error, Action::TurnOff),
        Shell::NotListed | Shell::Outdated => Report::single(
            line(LineState::Approval).note("gnome_log_out"),
            Some(Action::TurnOff),
        ),
        Shell::Listed {
            state: ERROR,
            error,
        } => failed("gnome_error", Some(error.clone()), Action::TurnOff),
        _ if running && version.is_some_and(|version| version < INTERFACE_VERSION) => {
            Report::single(
                line(LineState::Restart).note("gnome_older"),
                Some(Action::TurnOff),
            )
        }
        _ if running => Report::single(line(LineState::Installed), Some(Action::TurnOff)),
        Shell::Listed { .. } => match error {
            Some(error) => failed("gnome_enable_failed", Some(error), Action::TurnOn),
            None => Report::single(
                line(LineState::DisabledInGnome).note("gnome_turn_on"),
                Some(Action::TurnOn),
            ),
        },
    }
}

/// What the last change could not do. Its lock also keeps two changes from crossing.
static LAST_ERROR: Mutex<Option<String>> = Mutex::new(None);

/// Asks the Shell to enable or disable the extension. It only knows one that was there when the
/// session began, so right after an install this fails until the next log-out and in, which is
/// expected and no error. The files belong to the package and stay.
fn switch(enabled: bool) {
    let mut last_error = LAST_ERROR.lock().unwrap_or_else(PoisonError::into_inner);
    let verb = if enabled { "enable" } else { "disable" };
    let result = run("gnome-extensions", &[verb.to_string(), UUID.to_string()]);
    *last_error = result
        .err()
        .filter(|_| !matches!(shell(), Shell::NotListed | Shell::Outdated))
        .map(|err| format!("{err:#}"));
    if let Some(err) = last_error.as_deref() {
        log::warn!("could not {verb} the GNOME extension: {err}");
    }
}

/// At startup, enables the extension unless the person turned it off. Off, nothing is run: what the
/// person enables in GNOME itself stays.
pub fn enable_in_background(app: AppHandle) {
    if !applies() {
        return;
    }
    std::thread::spawn(move || match app.state::<AppState>().gnome_extension() {
        Ok(true) => switch(true),
        Ok(false) => {}
        Err(err) => log::warn!("{err:#}"),
    });
}

pub fn report(app: &AppHandle) -> Result<Option<Report>> {
    if !applies() {
        return Ok(None);
    }
    let enabled = app.state::<AppState>().gnome_extension()?;
    let error = LAST_ERROR
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .clone();
    Ok(Some(state_of(
        enabled,
        metadata_file().is_some(),
        &shell(),
        version(),
        error,
    )))
}

/// Saves the preference and applies it, and the dictation shortcuts follow: GNOME's own serve while
/// the extension does not.
pub fn set_enabled(app: &AppHandle, enabled: bool) -> Result<()> {
    app.state::<AppState>().set_gnome_extension(enabled)?;
    if applies() {
        switch(enabled);
        if !enabled {
            // The Shell lets go of the name a moment later; the shortcuts depend on it.
            for _ in 0..10 {
                if !present() {
                    break;
                }
                std::thread::sleep(Duration::from_millis(200));
            }
        }
        crate::shortcuts::register(app);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_call_names_the_interface_method_and_its_argument() {
        let args = call_args("Paste", PasteKey::ShiftInsert.id());
        assert_eq!(args[0], "call");
        assert!(args.windows(2).any(|pair| pair == ["--dest", DESTINATION]));
        assert!(args
            .windows(2)
            .any(|pair| pair == ["--object-path", OBJECT_PATH]));
        assert!(args
            .windows(2)
            .any(|pair| pair[0] == "--method" && pair[1] == "io.github.holetz.eclume.Shell.Paste"));
        assert_eq!(args.last().map(String::as_str), Some("shift-insert"));
    }

    #[test]
    fn only_a_true_reply_counts_as_sent() {
        assert!(replied_true("(true,)\n"));
        assert!(!replied_true("(false,)"));
        assert!(!replied_true(""));
    }

    #[test]
    fn the_version_is_read_from_the_property_reply() {
        assert_eq!(parse_version("(<uint32 3>,)\n"), Some(3));
        assert_eq!(parse_version("(<uint32 2>,)"), Some(2));
        assert_eq!(parse_version("(<3>,)"), Some(3));
        assert_eq!(parse_version(""), None);
        assert_eq!(parse_version("(<'3'>,)"), None);
        assert_eq!(parse_version("(true,)"), None);
        let args = property_args("Version");
        assert!(args
            .windows(2)
            .any(|pair| pair[0] == "--method" && pair[1] == "org.freedesktop.DBus.Properties.Get"));
        assert_eq!(&args[args.len() - 2..], [DESTINATION, "Version"]);
    }

    #[test]
    fn the_session_is_gnome_when_the_desktop_list_says_so() {
        assert!(is_gnome("ubuntu:GNOME"));
        assert!(is_gnome("GNOME"));
        assert!(!is_gnome("KDE"));
        assert!(!is_gnome(""));
    }

    #[test]
    fn the_interface_names_match_the_extension() {
        let source = include_str!("../../gnome-extension/extension.js");
        assert!(source.contains(&format!("\"{DESTINATION}\"")));
        assert!(source.contains(&format!("\"{OBJECT_PATH}\"")));
        let metadata = include_str!("../../gnome-extension/metadata.json");
        assert!(metadata.contains(&format!("\"{UUID}\"")));
    }

    fn listed(state: u32) -> Shell {
        Shell::Listed {
            state,
            error: String::new(),
        }
    }

    fn of(enabled: bool, shell: Shell, version: Option<u32>) -> (LineState, Option<Action>) {
        let report = state_of(enabled, true, &shell, version, None);
        (report.lines[0].state, report.action)
    }

    #[test]
    fn the_shell_reply_says_whether_it_knows_the_extension_and_how_it_is() {
        assert_eq!(
            parse_info("({'uuid': <'a@b'>, 'state': <1.0>, 'error': <''>},)"),
            listed(1)
        );
        assert_eq!(
            parse_info("({'state': <3.0>, 'error': <'boom'>},)"),
            Shell::Listed {
                state: 3,
                error: "boom".to_string()
            }
        );
        assert_eq!(parse_info("(@a{sv} {},)"), Shell::NotListed);
        assert_eq!(parse_info(""), Shell::Silent);
    }

    #[test]
    fn on_off_and_update_show_what_the_shell_has() {
        let off = Some(Action::TurnOff);
        let on = Some(Action::TurnOn);
        assert_eq!(of(true, listed(1), Some(3)), (LineState::Installed, off));
        // After an update the session still runs the version it loaded.
        assert_eq!(of(true, listed(1), Some(2)), (LineState::Restart, off));
        assert_eq!(of(true, Shell::NotListed, None), (LineState::Approval, off));
        assert_eq!(of(true, listed(2), None), (LineState::DisabledInGnome, on));
        assert_eq!(of(true, listed(3), None), (LineState::Failed, off));
        assert_eq!(of(true, listed(4), None), (LineState::Unavailable, off));
        assert_eq!(of(true, Shell::Silent, None), (LineState::Failed, off));
        // Turned off here, and then enabled in GNOME by the person.
        assert_eq!(of(false, listed(2), None), (LineState::Off, on));
        assert_eq!(of(false, Shell::NotListed, None), (LineState::Off, on));
        assert_eq!(of(false, listed(1), Some(3)), (LineState::Installed, off));
        let report = state_of(true, false, &Shell::NotListed, None, None);
        assert_eq!(report.lines[0].state, LineState::NotFound);
        assert_eq!(report.action, None);
    }

    #[test]
    fn the_version_the_app_expects_is_the_extensions() {
        let source = include_str!("../../gnome-extension/extension.js");
        assert!(source.contains(&format!(
            "get Version() {{\n    return {INTERFACE_VERSION};"
        )));
    }

    #[test]
    fn an_unsupported_gnome_is_said_whatever_the_preference() {
        // As GNOME Shell 50.1 answers for an extension that declares 46 to 48.
        let shell = parse_info(
            "({'uuid': <'dictation@eclume.holetz.github.io'>, 'state': <4.0>, 'error': <''>, \
             'enabled': <true>},)",
        );
        for enabled in [true, false] {
            let report = state_of(enabled, true, &shell, None, None);
            assert_eq!(report.lines[0].state, LineState::Unavailable);
            assert_eq!(report.lines[0].note, Some("gnome_version"));
        }
    }

    #[test]
    fn an_update_that_names_this_gnome_asks_for_a_new_session() {
        assert_eq!(
            of(true, Shell::Outdated, None),
            (LineState::Approval, Some(Action::TurnOff))
        );
        assert_eq!(
            of(false, Shell::Outdated, None),
            (LineState::Off, Some(Action::TurnOn))
        );
        let metadata = r#"{"shell-version": ["49", "50"]}"#;
        assert!(names_gnome(metadata, "(<'50.1'>,)\n"));
        assert!(names_gnome(metadata, "(<'49'>,)"));
        assert!(!names_gnome(metadata, "(<'51.beta'>,)"));
        assert!(!names_gnome(metadata, "(<'5'>,)"));
        assert!(!names_gnome(metadata, ""));
        assert!(!names_gnome("not json", "(<'50.1'>,)"));
        assert!(!names_gnome("{}", "(<'50.1'>,)"));
    }

    #[test]
    fn every_failure_says_what_to_do() {
        let errored = |error: &str| Shell::Listed {
            state: ERROR,
            error: error.to_string(),
        };
        for (enabled, shell, error, note) in [
            (true, Shell::Silent, None, "gnome_silent"),
            (true, errored(""), None, "gnome_error"),
            (true, errored("boom"), None, "gnome_error"),
            (true, listed(2), Some("no"), "gnome_enable_failed"),
            (false, listed(1), Some("no"), "gnome_still_on"),
        ] {
            let report = state_of(enabled, true, &shell, None, error.map(str::to_string));
            assert_eq!(report.lines[0].state, LineState::Failed);
            assert_eq!(report.lines[0].note, Some(note));
            assert!(report.action.is_some());
        }
    }

    #[cfg(unix)]
    #[test]
    fn a_program_that_does_not_end_is_killed() {
        let start = Instant::now();
        let error = run_within("sleep", &["30".to_string()], Duration::from_millis(100));
        assert!(error.is_err());
        assert!(start.elapsed() < Duration::from_secs(10));
    }
}
