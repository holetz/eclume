//! Installs the OpenCode Desktop dictation plugin (`desktop/opencode-plugin/`): at startup, when the
//! person has an OpenCode config folder, the app writes the plugin's files into
//! `<opencode config>/plugins/eclume-dictation/`, where OpenCode Desktop discovers GUI plugins, with
//! a `config.js` naming this executable (the plugin runs it as `--dictate-stdin`). OpenCode asks the
//! person to approve the plugin once per content hash, so a file is rewritten only when its content
//! differs. Without an OpenCode config folder nothing is written. Turned off, the app removes the
//! files it wrote, and only them. Contract:
//! `docs/standards/code/desktop-interface.md` §The OpenCode plugin.

use std::ffi::OsString;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, PoisonError};

use anyhow::{bail, Context, Result};
use tauri::{AppHandle, Manager};

use crate::integrations::{Action, Line, LineState, Report};
use crate::state::AppState;

/// How the app's `config.js` starts: what tells its folder from a copy the person made.
const CONFIG_HEADER: &str = "// Written by the eclume desktop app at startup";
const CONFIG_FILE: &str = "config.js";

/// The plugin's folder under `<opencode config>/plugins/`, the `id` of its `plugin.toml`.
pub const PLUGIN_DIR: &str = "eclume-dictation";

/// The plugin's files, embedded at build time. `config.js` is not among them: the development copy
/// names the binary on PATH, the installed one is written by [`config_js`].
const FILES: &[(&str, &str)] = &[
    (
        "plugin.toml",
        include_str!("../../opencode-plugin/plugin.toml"),
    ),
    ("init.js", include_str!("../../opencode-plugin/init.js")),
    (
        "lib/dictation.js",
        include_str!("../../opencode-plugin/lib/dictation.js"),
    ),
    (
        "icons/microphone.svg",
        include_str!("../../opencode-plugin/icons/microphone.svg"),
    ),
];

/// What the last run could not do. Its lock also keeps two runs from crossing.
static LAST_ERROR: Mutex<Option<String>> = Mutex::new(None);

fn config_dir() -> Option<PathBuf> {
    opencode_config_dir(
        std::env::var_os("XDG_CONFIG_HOME"),
        std::env::var_os("HOME").or_else(|| std::env::var_os("USERPROFILE")),
    )
}

/// Applies the preference. A development build writes nothing: it would point the plugin at the
/// `target/` binary, as autostart would.
fn run(app: &AppHandle) {
    if cfg!(debug_assertions) {
        return;
    }
    let mut last_error = LAST_ERROR.lock().unwrap_or_else(PoisonError::into_inner);
    let result = app
        .state::<AppState>()
        .opencode_plugin()
        .and_then(|enabled| {
            let Some(config_dir) = config_dir() else {
                return Ok(());
            };
            apply(&config_dir, binary().as_deref(), enabled)
        });
    *last_error = result.err().map(|err| format!("{err:#}"));
    if let Some(err) = last_error.as_deref() {
        log::warn!("could not change the OpenCode dictation plugin: {err}");
    }
}

/// Runs off the startup thread and never fails the start.
pub fn install_in_background(app: AppHandle) {
    std::thread::spawn(move || run(&app));
}

/// Writes the plugin, or removes what the app wrote of it.
fn apply(config_dir: &Path, binary: Option<&Path>, enabled: bool) -> Result<()> {
    if !enabled {
        return remove(config_dir);
    }
    let binary = binary.context("the executable's path is unknown")?;
    if let Installed::Written(count) = install(config_dir, binary)? {
        log::info!("wrote {count} file(s) of the OpenCode dictation plugin");
    }
    Ok(())
}

fn plugin_dir(config_dir: &Path) -> PathBuf {
    config_dir.join("plugins").join(PLUGIN_DIR)
}

fn is_link(path: &Path) -> bool {
    fs::symlink_metadata(path).is_ok_and(|meta| meta.file_type().is_symlink())
}

/// The files in the plugin's folder that are the app's to remove, `config.js` last so that a removal
/// that stops halfway is finished later. With the app's `config.js`, every file it writes is its own,
/// of whatever version; without any `config.js`, only those with exactly the content it ships;
/// with another `config.js`, none: the folder is a copy the person made.
fn owned(dir: &Path) -> Vec<PathBuf> {
    if is_link(dir) {
        return Vec::new();
    }
    let config = dir.join(CONFIG_FILE);
    let written_by_app = match fs::read_to_string(&config) {
        Ok(content) if content.starts_with(CONFIG_HEADER) => true,
        Ok(_) => return Vec::new(),
        Err(_) => false,
    };
    let mut files = Vec::new();
    for (name, content) in FILES
        .iter()
        .copied()
        .map(|(name, content)| (name, Some(content)))
        .chain([(CONFIG_FILE, None)])
    {
        let path = dir.join(name);
        if path.parent().is_some_and(is_link) {
            continue;
        }
        let partial = path.with_extension("eclume-partial");
        if partial.is_file() {
            files.push(partial);
        }
        let ours = written_by_app
            || content.is_some_and(|content| {
                fs::read(&path).is_ok_and(|current| current == content.as_bytes())
            });
        if ours && path.is_file() {
            files.push(path);
        }
    }
    files
}

/// Removes what the app wrote. A file of the person stays, and so does its folder.
fn remove(config_dir: &Path) -> Result<()> {
    let dir = plugin_dir(config_dir);
    if is_link(&dir) {
        bail!(
            "{} is a link the app did not make: remove it yourself",
            dir.display()
        );
    }
    for path in owned(&dir) {
        fs::remove_file(&path).with_context(|| format!("failed to remove {}", path.display()))?;
    }
    for folder in [dir.join("lib"), dir.join("icons"), dir] {
        // Only an empty folder goes; a folder that is not empty is not an error here.
        let _ = fs::remove_dir(folder);
    }
    Ok(())
}

/// Whether every file of the plugin is there as this app writes it.
fn is_installed(config_dir: &Path, binary: &Path) -> bool {
    let dir = plugin_dir(config_dir);
    let holds = |name: &str, content: &str| {
        fs::read(dir.join(name)).is_ok_and(|current| current == content.as_bytes())
    };
    FILES.iter().all(|(name, content)| holds(name, content))
        && config_js(binary).is_ok_and(|config| holds(CONFIG_FILE, &config))
}

/// What the window says of the plugin. Whether OpenCode approved it, the app cannot know.
fn state_of(
    config_dir: Option<&Path>,
    binary: Option<&Path>,
    enabled: bool,
    error: Option<String>,
) -> Report {
    let line = |state| Line::new("opencode", state);
    let Some(config_dir) = config_dir.filter(|dir| dir.is_dir()) else {
        return Report::single(line(LineState::NotFound).note("opencode_not_found"), None);
    };
    let dir = plugin_dir(config_dir);
    let installed = binary.is_some_and(|binary| is_installed(config_dir, binary));
    let failed = |note, reason: Option<String>, action| {
        let mut failed = line(LineState::Failed).note(note);
        failed.reason = reason;
        Report::single(failed, Some(action))
    };
    if !enabled {
        // Through a link the plugin keeps running, whatever the preference says.
        return if is_link(&dir) {
            failed("opencode_link", error, Action::TurnOn)
        } else if !owned(&dir).is_empty() {
            failed("opencode_left", error, Action::TurnOff)
        } else if error.is_some() {
            failed("opencode_off_failed", error, Action::TurnOn)
        } else {
            Report::single(line(LineState::Off), Some(Action::TurnOn))
        };
    }
    if installed {
        return Report::single(
            line(LineState::Installed).note("opencode_approval"),
            Some(Action::TurnOff),
        );
    }
    if error.is_some() {
        return failed("opencode_install_failed", error, Action::Install);
    }
    Report::single(line(LineState::NotInstalled), Some(Action::Install))
}

pub fn report(app: &AppHandle) -> Result<Option<Report>> {
    let enabled = app.state::<AppState>().opencode_plugin()?;
    let error = LAST_ERROR
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .clone();
    Ok(Some(state_of(
        config_dir().as_deref(),
        binary().as_deref(),
        enabled,
        error,
    )))
}

/// Saves the preference and applies it.
pub fn set_enabled(app: &AppHandle, enabled: bool) -> Result<()> {
    app.state::<AppState>().set_opencode_plugin(enabled)?;
    run(app);
    Ok(())
}

/// OpenCode's global config folder, the same on every platform (opencode.ai/docs/config,
/// Locations): `$XDG_CONFIG_HOME/opencode`, else `~/.config/opencode`.
fn opencode_config_dir(
    xdg_config_home: Option<OsString>,
    home: Option<OsString>,
) -> Option<PathBuf> {
    Some(config_home(xdg_config_home, home)?.join("opencode"))
}

/// `$XDG_CONFIG_HOME`, else `~/.config`.
pub(crate) fn config_home(
    xdg_config_home: Option<OsString>,
    home: Option<OsString>,
) -> Option<PathBuf> {
    let xdg = xdg_config_home
        .filter(|dir| !dir.is_empty())
        .map(PathBuf::from)
        .filter(|dir| dir.is_absolute());
    xdg.or_else(|| {
        home.filter(|dir| !dir.is_empty())
            .map(|home| PathBuf::from(home).join(".config"))
    })
}

/// The executable another program should run: an AppImage's own path (`$APPIMAGE`), since the mounted
/// `current_exe` changes on every start and would ask for a new approval each time.
pub(crate) fn binary() -> Option<PathBuf> {
    std::env::var_os("APPIMAGE")
        .filter(|path| !path.is_empty())
        .map(PathBuf::from)
        .or_else(|| std::env::current_exe().ok())
}

/// What an install did.
#[derive(Debug, PartialEq, Eq)]
pub enum Installed {
    /// No OpenCode config folder: nothing written.
    NoOpenCode,
    /// Every file already had this content.
    Unchanged,
    /// This many files were written.
    Written(usize),
}

/// Writes the plugin into `<config_dir>/plugins/eclume-dictation/`, rewriting only the files whose
/// content differs.
pub fn install(config_dir: &Path, binary: &Path) -> Result<Installed> {
    if !config_dir.is_dir() {
        return Ok(Installed::NoOpenCode);
    }
    let dir = plugin_dir(config_dir);
    let config = config_js(binary)?;
    let mut written = 0;
    for (name, content) in FILES
        .iter()
        .copied()
        .chain([(CONFIG_FILE, config.as_str())])
    {
        let path = dir.join(name);
        if write_if_differs(&path, content.as_bytes())
            .with_context(|| format!("failed to write {}", path.display()))?
        {
            written += 1;
        }
    }
    Ok(if written == 0 {
        Installed::Unchanged
    } else {
        Installed::Written(written)
    })
}

/// The installed `config.js`: the executable's path as a JSON string, which is a JS string literal.
fn config_js(binary: &Path) -> Result<String> {
    let path = binary
        .to_str()
        .with_context(|| format!("the executable's path is not UTF-8: {}", binary.display()))?;
    Ok(format!(
        "{CONFIG_HEADER}: the executable the plugin runs.\n\
         module.exports = {{ binary: {} }}\n",
        serde_json::to_string(path)?
    ))
}

/// Writes `content` unless the file already holds it, through a sibling temporary file renamed into
/// place, so nobody reads half a file. Returns whether it wrote.
pub(crate) fn write_if_differs(path: &Path, content: &[u8]) -> io::Result<bool> {
    if fs::read(path).is_ok_and(|current| current == content) {
        return Ok(false);
    }
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    let partial = path.with_extension("eclume-partial");
    fs::write(&partial, content)?;
    fs::rename(&partial, path)?;
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "eclume-opencode-plugin-{name}-{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn plugin(config_dir: &Path) -> PathBuf {
        config_dir.join("plugins").join(PLUGIN_DIR)
    }

    #[test]
    fn a_fresh_install_writes_every_file_and_names_the_binary() {
        let config_dir = temp_dir("fresh");
        let binary = Path::new("/opt/eclume/eclume-desktop");
        assert_eq!(
            install(&config_dir, binary).unwrap(),
            Installed::Written(FILES.len() + 1)
        );
        for (name, content) in FILES {
            assert_eq!(
                fs::read_to_string(plugin(&config_dir).join(name)).unwrap(),
                *content
            );
        }
        let config = fs::read_to_string(plugin(&config_dir).join("config.js")).unwrap();
        assert!(config.contains(r#"module.exports = { binary: "/opt/eclume/eclume-desktop" }"#));
        assert!(!plugin(&config_dir).join("config.eclume-partial").exists());
        fs::remove_dir_all(&config_dir).unwrap();
    }

    #[test]
    fn a_rerun_writes_nothing_and_a_changed_file_alone_is_rewritten() {
        let config_dir = temp_dir("rerun");
        let binary = Path::new("/usr/bin/eclume-desktop");
        install(&config_dir, binary).unwrap();
        let init = plugin(&config_dir).join("init.js");
        let before = fs::metadata(&init).unwrap().modified().unwrap();
        assert_eq!(install(&config_dir, binary).unwrap(), Installed::Unchanged);
        assert_eq!(fs::metadata(&init).unwrap().modified().unwrap(), before);

        fs::write(&init, "// edited").unwrap();
        assert_eq!(install(&config_dir, binary).unwrap(), Installed::Written(1));
        assert_eq!(fs::read_to_string(&init).unwrap(), FILES[1].1);

        // Another executable path changes config.js only.
        assert_eq!(
            install(&config_dir, Path::new("/home/a/eclume.AppImage")).unwrap(),
            Installed::Written(1)
        );
        fs::remove_dir_all(&config_dir).unwrap();
    }

    #[test]
    fn without_an_opencode_folder_nothing_is_written() {
        let parent = temp_dir("missing");
        let config_dir = parent.join("opencode");
        assert_eq!(
            install(&config_dir, Path::new("/usr/bin/eclume-desktop")).unwrap(),
            Installed::NoOpenCode
        );
        assert!(!config_dir.exists());
        fs::remove_dir_all(&parent).unwrap();
    }

    #[test]
    fn the_config_path_escapes_as_a_js_string() {
        let config = config_js(Path::new(
            r#"C:\Program Files\eclume "x"\eclume-desktop.exe"#,
        ))
        .unwrap();
        assert!(config.contains(r#"binary: "C:\\Program Files\\eclume \"x\"\\eclume-desktop.exe""#));
    }

    #[test]
    fn the_opencode_folder_is_xdg_else_home_config() {
        assert_eq!(
            opencode_config_dir(Some("/x/config".into()), Some("/home/a".into())),
            Some(PathBuf::from("/x/config/opencode"))
        );
        assert_eq!(
            opencode_config_dir(None, Some("/home/a".into())),
            Some(PathBuf::from("/home/a/.config/opencode"))
        );
        // An empty or relative XDG_CONFIG_HOME is ignored, as the XDG spec says.
        assert_eq!(
            opencode_config_dir(Some("".into()), Some("/home/a".into())),
            Some(PathBuf::from("/home/a/.config/opencode"))
        );
        assert_eq!(
            opencode_config_dir(Some("rel".into()), Some("/home/a".into())),
            Some(PathBuf::from("/home/a/.config/opencode"))
        );
        assert_eq!(opencode_config_dir(None, None), None);
    }

    #[test]
    fn the_embedded_manifest_is_the_plugins() {
        let manifest = FILES[0].1;
        assert!(manifest.contains(&format!("id = \"{PLUGIN_DIR}\"")));
        assert!(manifest.contains(r#"capabilities = ["microphone", "process"]"#));
    }

    fn state(config_dir: &Path, binary: &Path, enabled: bool) -> (LineState, Option<Action>) {
        let report = state_of(Some(config_dir), Some(binary), enabled, None);
        (report.lines[0].state, report.action)
    }

    #[test]
    fn off_removes_the_plugin_stays_off_after_an_update_and_on_writes_it_again() {
        let config_dir = temp_dir("toggle");
        let old = Path::new("/opt/eclume/old");
        let new = Path::new("/opt/eclume/new");
        apply(&config_dir, Some(old), true).unwrap();
        assert_eq!(
            state(&config_dir, old, true),
            (LineState::Installed, Some(Action::TurnOff))
        );

        apply(&config_dir, Some(old), false).unwrap();
        assert!(!plugin(&config_dir).exists());
        assert!(config_dir.join("plugins").is_dir());
        // The start of a later version of the app writes nothing.
        apply(&config_dir, Some(new), false).unwrap();
        assert!(!plugin(&config_dir).exists());
        assert_eq!(
            state(&config_dir, new, false),
            (LineState::Off, Some(Action::TurnOn))
        );

        apply(&config_dir, Some(new), true).unwrap();
        assert!(is_installed(&config_dir, new));
        // An update changes the binary: not what this app writes until it writes it again.
        assert_eq!(
            state(&config_dir, old, true),
            (LineState::NotInstalled, Some(Action::Install))
        );
        fs::remove_dir_all(&config_dir).unwrap();
    }

    #[test]
    fn off_removes_an_older_version_and_keeps_what_the_person_put_there() {
        let config_dir = temp_dir("keep");
        apply(&config_dir, Some(Path::new("/opt/eclume/app")), true).unwrap();
        let dir = plugin(&config_dir);
        fs::write(dir.join("init.js"), "// an older plugin").unwrap();
        fs::write(dir.join("lib/notes.txt"), "mine").unwrap();
        apply(&config_dir, None, false).unwrap();
        assert!(!dir.join("init.js").exists());
        assert!(!dir.join(CONFIG_FILE).exists());
        assert!(!dir.join("icons").exists());
        assert_eq!(
            fs::read_to_string(dir.join("lib/notes.txt")).unwrap(),
            "mine"
        );
        fs::remove_dir_all(&config_dir).unwrap();
    }

    #[test]
    fn a_copy_the_person_made_is_not_removed() {
        let config_dir = temp_dir("own-copy");
        let dir = plugin(&config_dir);
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join(CONFIG_FILE), "module.exports = {}").unwrap();
        fs::write(dir.join("init.js"), FILES[1].1).unwrap();
        apply(&config_dir, None, false).unwrap();
        assert!(dir.join("init.js").exists() && dir.join(CONFIG_FILE).exists());
        assert_eq!(
            state(&config_dir, Path::new("/opt/eclume/app"), false),
            (LineState::Off, Some(Action::TurnOn))
        );
        fs::remove_dir_all(&config_dir).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn a_linked_folder_is_left_alone_and_said() {
        let config_dir = temp_dir("linked");
        let target = config_dir.join("elsewhere");
        fs::create_dir_all(&target).unwrap();
        fs::write(target.join("init.js"), FILES[1].1).unwrap();
        fs::create_dir_all(config_dir.join("plugins")).unwrap();
        std::os::unix::fs::symlink(&target, plugin(&config_dir)).unwrap();
        assert!(apply(&config_dir, None, false).is_err());
        assert!(target.join("init.js").exists());
        let report = state_of(Some(&config_dir), None, false, None);
        assert_eq!(report.lines[0].state, LineState::Failed);
        assert_eq!(report.lines[0].note, Some("opencode_link"));
        fs::remove_dir_all(&config_dir).unwrap();
    }

    #[test]
    fn without_opencode_there_is_nothing_to_turn_on_or_off() {
        let parent = temp_dir("absent");
        let report = state_of(Some(&parent.join("opencode")), None, true, None);
        assert_eq!(report.lines[0].state, LineState::NotFound);
        assert_eq!(report.action, None);
        apply(&parent.join("opencode"), None, false).unwrap();
        assert!(!parent.join("opencode").exists());
        fs::remove_dir_all(&parent).unwrap();
    }

    #[test]
    fn every_failure_says_what_to_do() {
        let config_dir = temp_dir("failures");
        let binary = Path::new("/opt/eclume/app");
        let note = |enabled, error: Option<&str>| {
            let report = state_of(
                Some(&config_dir),
                Some(binary),
                enabled,
                error.map(str::to_string),
            );
            assert_eq!(report.lines[0].state, LineState::Failed);
            (report.lines[0].note, report.action)
        };
        assert_eq!(
            note(true, Some("denied")),
            (Some("opencode_install_failed"), Some(Action::Install))
        );
        assert_eq!(
            note(false, Some("denied")),
            (Some("opencode_off_failed"), Some(Action::TurnOn))
        );
        apply(&config_dir, Some(binary), true).unwrap();
        // Off, the files still there and no failure kept: a later visit of the tab.
        assert_eq!(
            note(false, None),
            (Some("opencode_left"), Some(Action::TurnOff))
        );
        fs::remove_dir_all(&config_dir).unwrap();
    }
}
