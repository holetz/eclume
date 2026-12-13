//! The GNOME Shell extension (`desktop/gnome-extension`), which on GNOME Wayland does what an app
//! cannot: it hears the dictation keys go down and up (calling the single-instance `--dictate-*`
//! hand-off), types the paste key into the focused window and, from interface `Version` 3, places
//! the app's dictation indicator and gives the focus back. It draws nothing of its own. The app's
//! side is small: it asks the extension over the session bus through `gdbus` (already a GNOME
//! dependency, like `gsettings`), and without the extension everything stays as it was.

use std::process::{Command, Stdio};

use anyhow::{bail, Context, Result};
use eclume_dictation::paste::PasteKey;

/// The extension's uuid, its directory name under `/usr/share/gnome-shell/extensions/`.
pub const UUID: &str = "dictation@eclume.holetz.github.io";
const DESTINATION: &str = "io.github.holetz.eclume.Shell";
const OBJECT_PATH: &str = "/io/github/holetz/eclume/Shell";
/// A reply that takes longer than this is a Shell that is not answering.
const CALL_TIMEOUT_SECONDS: &str = "2";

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
    let output = Command::new(program)
        .args(args)
        .stdin(Stdio::null())
        .output()
        .with_context(|| format!("{program} not found"))?;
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

/// Asks the Shell to enable the extension; it only knows one that was there when the session
/// began, so right after an install this fails until the next log-out and in, which is expected.
pub fn enable_in_background() {
    if !applies() {
        return;
    }
    std::thread::spawn(|| {
        if let Err(err) = run(
            "gnome-extensions",
            &["enable".to_string(), UUID.to_string()],
        ) {
            log::debug!("the GNOME extension is not enabled: {err:#}");
        }
    });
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
}
