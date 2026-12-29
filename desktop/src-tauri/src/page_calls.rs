//! What the browser extension says of the calls on its pages, so a recording ends with its call and
//! not when the browser lets go of the mic.
//!
//! The browser starts this executable for each message (native messaging: JSON after its length, on
//! stdin and stdout), only for the extensions [`register`] names. That process leaves one small file
//! per event in a folder and exits; the detection loop of the open app takes them ([`take`]).
//! Contract: `docs/standards/code/browser-extension.md` §The desktop app.

use std::fs;
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime};

use anyhow::{ensure, Context, Result};
use eclume_detect::PageCall;
use serde::Deserialize;
use serde_json::json;

use crate::dictate_cli::config_dir;
use crate::opencode_plugin::{binary, write_if_differs};

/// The host's name in the browsers and in `extension/src/background/chrome.ts`.
const HOST: &str = "io.github.holetz.eclume";
/// Where a Chromium browser looks for hosts, under its config folder.
const HOSTS: &str = "NativeMessagingHosts";
/// The first argument the browser gives a host starts with this, followed by the extension's id.
const CALLER: &str = "chrome-extension://";
/// Under the app's config folder.
const FOLDER: &str = "page-calls";
const MAX_MESSAGE_BYTES: u32 = 4 * 1024;
/// An event the app did not take in this time says nothing about now.
const STALE: Duration = Duration::from_secs(60);

#[derive(Deserialize)]
struct Message {
    #[serde(rename = "type")]
    kind: Kind,
    #[serde(default)]
    call: String,
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
enum Kind {
    /// Only asks whether the app is installed.
    Hello,
    Started,
    Gone,
    Back,
    Ended,
}

impl Message {
    fn parse(content: &[u8]) -> Result<Self> {
        let message: Self = serde_json::from_slice(content)?;
        let call = &message.call;
        ensure!(
            matches!(message.kind, Kind::Hello)
                || (1..=64).contains(&call.len())
                    && call.chars().all(|c| c.is_ascii_alphanumeric() || c == '-'),
            "the message names no call"
        );
        Ok(message)
    }

    fn event(self) -> Option<PageCall> {
        match self.kind {
            Kind::Hello => None,
            Kind::Started => Some(PageCall::Started(self.call)),
            Kind::Gone => Some(PageCall::Gone(self.call)),
            Kind::Back => Some(PageCall::Back(self.call)),
            Kind::Ended => Some(PageCall::Ended(self.call)),
        }
    }
}

/// Whether a browser started the process with a message of the extension.
pub fn requested(args: &[String]) -> bool {
    args.get(1).is_some_and(|arg| arg.starts_with(CALLER))
}

/// Takes the browser's message and answers it; returns the exit code.
pub fn main() -> i32 {
    let result = folder()
        .context("no config folder")
        .and_then(|dir| receive(io::stdin().lock(), &dir));
    if let Err(err) = &result {
        // The browser keeps it in its own log.
        eprintln!("eclume: {err:#}");
    }
    let answered = answer(io::stdout().lock(), result.is_ok());
    i32::from(result.is_err() || answered.is_err())
}

fn folder() -> Option<PathBuf> {
    config_dir().map(|dir| dir.join(FOLDER))
}

fn receive(mut input: impl Read, dir: &Path) -> Result<()> {
    let mut size = [0; 4];
    input.read_exact(&mut size)?;
    let size = u32::from_ne_bytes(size);
    ensure!(size <= MAX_MESSAGE_BYTES, "the message is too large");
    let mut content = vec![0; size as usize];
    input.read_exact(&mut content)?;
    if Message::parse(&content)?.event().is_some() {
        leave(dir, &content)?;
    }
    Ok(())
}

fn answer(mut output: impl Write, ok: bool) -> io::Result<()> {
    let content = json!({ "ok": ok }).to_string();
    let size = u32::try_from(content.len()).map_err(io::Error::other)?;
    output.write_all(&size.to_ne_bytes())?;
    output.write_all(content.as_bytes())?;
    output.flush()
}

/// Leaves an event for the app, whole or not at all. The browser starts one process at a time, so
/// the names, which begin with the moment, keep the order.
fn leave(dir: &Path, content: &[u8]) -> Result<()> {
    fs::create_dir_all(dir)?;
    for path in files(dir) {
        // With the app closed nobody takes them.
        if is_stale(&path) {
            let _ = fs::remove_file(path);
        }
    }
    let now = SystemTime::now().duration_since(SystemTime::UNIX_EPOCH)?;
    let name = format!("{:030}-{}", now.as_nanos(), std::process::id());
    let partial = dir.join(format!("{name}.partial"));
    fs::write(&partial, content)?;
    fs::rename(&partial, dir.join(format!("{name}.json")))?;
    Ok(())
}

fn files(dir: &Path) -> Vec<PathBuf> {
    let mut files: Vec<PathBuf> = fs::read_dir(dir)
        .into_iter()
        .flatten()
        .flatten()
        .map(|entry| entry.path())
        .collect();
    files.sort();
    files
}

/// A file whose age cannot be read, or with a date ahead of the clock, is not.
fn is_stale(path: &Path) -> bool {
    fs::metadata(path)
        .and_then(|meta| meta.modified())
        .ok()
        .and_then(|at| at.elapsed().ok())
        .is_some_and(|age| age > STALE)
}

/// The events that arrived since the last call, oldest first.
pub fn take() -> Vec<PageCall> {
    folder().map_or_else(Vec::new, |dir| take_from(&dir))
}

fn take_from(dir: &Path) -> Vec<PageCall> {
    let mut events = Vec::new();
    for path in files(dir) {
        if path.extension().is_none_or(|extension| extension != "json") {
            continue;
        }
        let stale = is_stale(&path);
        let message = fs::read(&path)
            .map_err(anyhow::Error::from)
            .and_then(|content| Message::parse(&content));
        // One that stays would be taken again at every pass.
        if let Err(err) = fs::remove_file(&path) {
            log::warn!("failed to remove {}: {err}", path.display());
            continue;
        }
        match message {
            Ok(message) if !stale => events.extend(message.event()),
            Ok(_) => {}
            Err(err) => log::warn!("a message of the browser extension was dropped: {err:#}"),
        }
    }
    events
}

/// The host's manifest: this executable, for these extensions and no other.
fn manifest(executable: &Path, extensions: &[String]) -> Result<String> {
    let path = executable
        .to_str()
        .with_context(|| format!("the path is not UTF-8: {}", executable.display()))?;
    let origins: Vec<String> = extensions
        .iter()
        .map(|id| format!("{CALLER}{id}/"))
        .collect();
    Ok(json!({
        "name": HOST,
        "description": "eclume desktop app",
        "path": path,
        "type": "stdio",
        "allowed_origins": origins,
    })
    .to_string())
}

/// Registers the host in the browsers with these config folders, or takes it out of them. One that
/// fails does not stop the others.
fn register_in(configs: &[PathBuf], executable: &Path, extensions: &[String], enabled: bool) {
    for config in configs {
        let path = config.join(HOSTS).join(format!("{HOST}.json"));
        let result = if enabled {
            manifest(executable, extensions)
                .and_then(|content| Ok(write_if_differs(&path, content.as_bytes()).map(drop)?))
        } else {
            match fs::remove_file(&path) {
                Err(err) if err.kind() != io::ErrorKind::NotFound => Err(err.into()),
                _ => Ok(()),
            }
        };
        if let Err(err) = result {
            log::warn!("failed to register in {}: {err:#}", path.display());
        }
    }
}

/// Lets these extensions reach the app, or takes that back. `configs` are the config folders of the
/// browsers on Linux; `dir` is a folder of the app.
#[cfg(target_os = "linux")]
pub fn register(configs: &[PathBuf], _dir: &Path, extensions: &[String], enabled: bool) {
    if let Some(executable) = binary() {
        register_in(configs, &executable, extensions, enabled);
    }
}

#[cfg(target_os = "macos")]
pub fn register(_configs: &[PathBuf], _dir: &Path, extensions: &[String], enabled: bool) {
    let (Some(executable), Some(home)) = (binary(), std::env::var_os("HOME")) else {
        return;
    };
    let support = PathBuf::from(home).join("Library/Application Support");
    let configs: Vec<PathBuf> = ["Google/Chrome", "Microsoft Edge", "Chromium"]
        .iter()
        .map(|browser| support.join(browser))
        .filter(|config| config.is_dir())
        .collect();
    register_in(&configs, &executable, extensions, enabled);
}

/// Windows: the browsers read the manifest's path from the registry of the person.
#[cfg(target_os = "windows")]
pub fn register(_configs: &[PathBuf], dir: &Path, extensions: &[String], enabled: bool) {
    let Some(executable) = binary() else {
        return;
    };
    register_in(&[dir.to_path_buf()], &executable, extensions, enabled);
    let path = dir.join(HOSTS).join(format!("{HOST}.json"));
    let user = winreg::RegKey::predef(winreg::enums::HKEY_CURRENT_USER);
    for browser in [r"Google\Chrome", r"Microsoft\Edge", "Chromium"] {
        let name = format!(r"Software\{browser}\{HOSTS}\{HOST}");
        let result = if enabled {
            user.create_subkey(&name)
                .and_then(|(key, _)| key.set_value("", &path.as_os_str()))
        } else {
            match user.delete_subkey(&name) {
                Err(err) if err.kind() != io::ErrorKind::NotFound => Err(err),
                _ => Ok(()),
            }
        };
        if let Err(err) = result {
            log::warn!("failed to register in {name}: {err}");
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir(name: &str) -> PathBuf {
        let dir =
            std::env::temp_dir().join(format!("eclume-page-calls-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        dir
    }

    fn framed(content: &str) -> Vec<u8> {
        let mut message = u32::try_from(content.len()).unwrap().to_ne_bytes().to_vec();
        message.extend(content.as_bytes());
        message
    }

    fn said(kind: &str, call: &str) -> Vec<u8> {
        framed(&json!({ "type": kind, "call": call, "site": "teams", "at": 1 }).to_string())
    }

    #[test]
    fn only_a_browser_with_an_extension_starts_the_host() {
        let args = |list: &[&str]| {
            list.iter()
                .map(|arg| (*arg).to_string())
                .collect::<Vec<_>>()
        };
        assert!(requested(&args(&["eclume", "chrome-extension://abc/"])));
        assert!(!requested(&args(&["eclume"])));
        assert!(!requested(&args(&["eclume", "--autostart"])));
    }

    #[test]
    fn the_events_reach_the_app_once_and_in_order() {
        let dir = temp_dir("order");
        assert_eq!(take_from(&dir), []);
        for (kind, call) in [
            ("started", "a-1"),
            ("gone", "a-1"),
            ("back", "a-1"),
            ("ended", "a-1"),
            ("started", "b-2"),
        ] {
            receive(said(kind, call).as_slice(), &dir).unwrap();
        }
        assert_eq!(
            take_from(&dir),
            [
                PageCall::Started("a-1".into()),
                PageCall::Gone("a-1".into()),
                PageCall::Back("a-1".into()),
                PageCall::Ended("a-1".into()),
                PageCall::Started("b-2".into()),
            ]
        );
        assert_eq!(take_from(&dir), []);
        assert_eq!(files(&dir), Vec::<PathBuf>::new());
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn a_hello_leaves_nothing_and_what_is_not_a_message_is_refused() {
        let dir = temp_dir("refused");
        receive(framed(r#"{"type":"hello"}"#).as_slice(), &dir).unwrap();
        for wrong in [
            said("ended", ""),
            said("ended", "../../x"),
            said("ended", &"x".repeat(65)),
            said("other", "a"),
            framed("no json"),
            framed(&" ".repeat(5_000)),
            vec![9, 0, 0, 0, b'{'],
            Vec::new(),
        ] {
            assert!(receive(wrong.as_slice(), &dir).is_err());
        }
        assert!(!dir.exists());
    }

    #[test]
    fn an_event_nobody_took_in_time_is_dropped() {
        let dir = temp_dir("stale");
        receive(said("ended", "old").as_slice(), &dir).unwrap();
        let old = files(&dir).remove(0);
        let hour_ago = SystemTime::now() - Duration::from_secs(3_600);
        let age = |path: &Path| {
            let file = fs::OpenOptions::new().write(true).open(path).unwrap();
            file.set_modified(hour_ago).unwrap();
        };
        age(&old);
        assert_eq!(take_from(&dir), []);
        assert!(!old.exists());

        // The host clears them too: with the app closed nobody else would.
        receive(said("ended", "old").as_slice(), &dir).unwrap();
        age(&files(&dir)[0]);
        receive(said("ended", "new").as_slice(), &dir).unwrap();
        assert_eq!(files(&dir).len(), 1);
        assert_eq!(take_from(&dir), [PageCall::Ended("new".into())]);
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn the_answer_is_framed_as_the_browser_reads_it() {
        let mut output = Vec::new();
        answer(&mut output, true).unwrap();
        assert_eq!(output, framed(r#"{"ok":true}"#));
    }

    #[test]
    fn the_host_is_registered_for_the_extensions_named_and_taken_out() {
        let config = temp_dir("register");
        let ids = ["abc".to_string(), "def".to_string()];
        let configs = [config.clone()];
        register_in(&configs, Path::new("/opt/eclume"), &ids, true);
        let path = config.join(HOSTS).join("io.github.holetz.eclume.json");
        let manifest: serde_json::Value =
            serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        assert_eq!(manifest["name"], HOST);
        assert_eq!(manifest["path"], "/opt/eclume");
        assert_eq!(manifest["type"], "stdio");
        assert_eq!(
            manifest["allowed_origins"],
            json!(["chrome-extension://abc/", "chrome-extension://def/"])
        );
        register_in(&configs, Path::new("/opt/eclume"), &ids, false);
        assert!(!path.exists());
        register_in(&configs, Path::new("/opt/eclume"), &ids, false);
        fs::remove_dir_all(&config).unwrap();
    }
}
