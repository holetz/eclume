//! Installs the browser extension (`extension/`) in the Chromium browsers of the person. On Linux,
//! at startup, the app puts the package, signed with a key of this computer, and a file that names
//! it in `<browser config>/External Extensions/`; the browser installs or updates it at its next
//! start. Where a browser takes nothing from there (Google Chrome on Linux, every browser on
//! Windows and macOS), the app keeps the extension unpacked in a folder for the person to load.
//! Contract: `docs/standards/code/browser-extension.md` §Installed by the desktop app.

use std::ffi::OsString;
use std::fs;
use std::io::{self, Cursor, Read, Write};
use std::path::{Path, PathBuf};
use std::sync::{Mutex, PoisonError};

use anyhow::{Context, Result};
use serde::Serialize;
use serde_json::{json, Value};
use tauri::{AppHandle, Manager};
use tauri_plugin_opener::OpenerExt;
use zip::ZipArchive;

use crate::crx::Key;
use crate::integrations::{Action, Line, LineState, Report};
use crate::opencode_plugin::{config_home, write_if_differs};
use crate::page_calls;
use crate::state::AppState;

/// The package `npm --prefix web run pack:extension` writes.
const ARCHIVE: &[u8] = include_bytes!("../../browser-extension/eclume-extension.zip");
/// Where a Chromium browser looks for extensions of other programs, under its config folder.
const EXTERNAL: &str = "External Extensions";
/// The signed package in that folder. A `.json` that points to a file of this name is the app's.
const PACKAGE: &str = "eclume-extension.crx";
/// Under the app's data: this module's folder, and in it the signing key and the unpacked copy.
const FOLDER: &str = "browser-extension";
const SIGNING_KEY: &str = "signing-key.pk8";
const UNPACKED: &str = "eclume-extension";
/// The id of a copy loaded by hand, from the `key` of its manifest.
const HAND_ID: &str = "heljcedokljpmmcfhjelipidkehldlci";
/// `location` of an extension loaded from a folder (`mojom::ManifestLocation::kUnpacked`).
const LOADED_FROM_FOLDER: u64 = 4;

struct Browser {
    id: &'static str,
    name: &'static str,
    extensions_page: &'static str,
    /// The config folder on Linux: under `~/.config`, or under the home when `in_home`.
    config: &'static str,
    in_home: bool,
    /// Whether it reads `External Extensions` of the person's own config folder. Google Chrome
    /// reads only the system's, which are root's.
    automatic: bool,
}

const BROWSERS: &[Browser] = &[
    Browser {
        id: "edge",
        name: "Microsoft Edge",
        extensions_page: "edge://extensions",
        config: "microsoft-edge",
        in_home: false,
        automatic: true,
    },
    Browser {
        id: "chromium",
        name: "Chromium",
        extensions_page: "chrome://extensions",
        config: "chromium",
        in_home: false,
        automatic: true,
    },
    Browser {
        id: "chromium-snap",
        name: "Chromium (snap)",
        extensions_page: "chrome://extensions",
        config: "snap/chromium/common/chromium",
        in_home: true,
        automatic: true,
    },
    Browser {
        id: "chrome",
        name: "Google Chrome",
        extensions_page: "chrome://extensions",
        config: "google-chrome",
        in_home: false,
        automatic: false,
    },
];

/// A browser with a config folder on this computer.
struct Found {
    browser: &'static Browser,
    config: PathBuf,
}

fn found(xdg_config_home: Option<OsString>, home: Option<OsString>) -> Vec<Found> {
    let config_home = config_home(xdg_config_home, home.clone());
    let home = home.filter(|dir| !dir.is_empty()).map(PathBuf::from);
    BROWSERS
        .iter()
        .filter_map(|browser| {
            let base = if browser.in_home { &home } else { &config_home };
            let config = base.as_ref()?.join(browser.config);
            config.is_dir().then_some(Found { browser, config })
        })
        .collect()
}

/// The browsers whose config folder the app reads: only on Linux do they install from it.
fn browsers() -> Vec<Found> {
    if cfg!(target_os = "linux") {
        found(
            std::env::var_os("XDG_CONFIG_HOME"),
            std::env::var_os("HOME"),
        )
    } else {
        Vec::new()
    }
}

/// Where the extension is in a browser.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum State {
    /// The person turned the installation off.
    Off,
    /// The browser installs it at its next start.
    Pending,
    Installed,
    /// The person removed it in the browser, which does not take it again.
    Removed,
    /// In the browser, which records it as turned off.
    Disabled,
    /// Loaded from a folder by the person; the app installs nothing.
    ByHand,
    /// Both the app's copy and one loaded by hand: the person removes one.
    Duplicated,
    /// The person has to load it.
    Manual,
}

/// Why a browser is [`State::Manual`].
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Manual {
    /// The system lets the browser install only from its store.
    Store,
    /// The browser takes extensions only from folders of the administrator.
    Administrator,
}

#[derive(Debug, Serialize)]
pub struct BrowserStatus {
    id: &'static str,
    name: &'static str,
    extensions_page: &'static str,
    state: State,
    /// The version the browser has from the app.
    version: Option<String>,
    manual: Option<Manual>,
    /// Turning it off may delete something: the browser has the app's copy, or its profile could
    /// not be read.
    #[serde(skip)]
    may_lose: bool,
}

/// What an installation could not do, in which browser.
#[derive(Debug, Clone)]
struct Failure {
    /// The browser's id; `None` when it is of no browser.
    browser: Option<&'static str>,
    /// The note of the line that says it.
    note: &'static str,
    error: String,
}

/// What the profiles of a browser say of the extension.
#[derive(Default)]
struct Copies {
    by_hand: bool,
    installed: Option<String>,
    /// A profile that has it does not record it as turned off.
    enabled: bool,
    removed: bool,
    /// A profile the app could not read: what it holds is unknown.
    unreadable: bool,
}

/// Whether the profile records the extension as turned off: `disable_reasons` with something in it
/// (seen in Chromium 153), or `state` 0 in earlier versions.
fn is_disabled(settings: &Value) -> bool {
    let reasons = &settings["disable_reasons"];
    reasons.as_array().is_some_and(|list| !list.is_empty())
        || reasons.as_u64().is_some_and(|bits| bits != 0)
        || settings["state"] == 0
}

fn copies(config: &Path, id: Option<&str>) -> Copies {
    let mut copies = Copies::default();
    for profile in fs::read_dir(config).into_iter().flatten().flatten() {
        let path = profile.path().join("Preferences");
        let Some(preferences) = read_json(&path) else {
            copies.unreadable |= path.is_file();
            continue;
        };
        let extensions = &preferences["extensions"];
        copies.by_hand |= extensions["settings"][HAND_ID]["location"] == LOADED_FROM_FOLDER;
        let Some(id) = id else {
            continue;
        };
        if let Some(version) = extensions["settings"][id]["manifest"]["version"].as_str() {
            copies.installed = Some(version.to_string());
            copies.enabled |= !is_disabled(&extensions["settings"][id]);
        }
        copies.removed |= extensions["external_uninstalls"]
            .as_array()
            .is_some_and(|ids| ids.iter().any(|removed| removed == id));
    }
    copies
}

fn read_json(path: &Path) -> Option<Value> {
    serde_json::from_slice(&fs::read(path).ok()?).ok()
}

fn browser_status(found: &Found, enabled: bool, id: Option<&str>) -> BrowserStatus {
    let Browser {
        id: browser,
        name,
        extensions_page,
        automatic,
        ..
    } = *found.browser;
    let copies = copies(&found.config, id);
    // A copy loaded by hand runs whatever the app does: it is said first.
    let state = if copies.by_hand {
        if enabled && copies.installed.is_some() {
            State::Duplicated
        } else {
            State::ByHand
        }
    } else if !automatic {
        State::Manual
    } else if !enabled {
        State::Off
    } else if copies.installed.is_some() && !copies.enabled {
        State::Disabled
    } else if copies.installed.is_some() {
        State::Installed
    } else if copies.removed {
        State::Removed
    } else {
        State::Pending
    };
    BrowserStatus {
        id: browser,
        name,
        extensions_page,
        state,
        // Without the key the app's copy cannot be told apart: its files in the folder are enough.
        may_lose: automatic
            && (copies.installed.is_some()
                || copies.unreadable
                || id.is_none()
                    && app_files(&found.config.join(EXTERNAL))
                        .is_ok_and(|files| !files.is_empty())),
        version: copies.installed,
        manual: (!automatic).then_some(Manual::Administrator),
    }
}

/// Windows and macOS: Chrome and Edge, installed or not, take it only from their stores.
fn store_only() -> Vec<BrowserStatus> {
    BROWSERS
        .iter()
        .filter(|browser| matches!(browser.id, "edge" | "chrome"))
        .map(|browser| BrowserStatus {
            id: browser.id,
            name: browser.name,
            extensions_page: browser.extensions_page,
            state: State::Manual,
            version: None,
            manual: Some(Manual::Store),
            may_lose: false,
        })
        .collect()
}

/// Installs, updates or removes the extension in each browser that takes it, and brings the unpacked
/// copy up to date if the person has one. A browser that fails does not stop the others.
fn apply(dir: &Path, browsers: &[Found], enabled: bool) -> Vec<Failure> {
    let mut failures = Vec::new();
    if dir.join(UNPACKED).is_dir() {
        if let Err(err) = unpack(dir) {
            failures.push(Failure {
                browser: None,
                note: "browser_failed",
                error: format!("{err:#}"),
            });
        }
    }
    let automatic = || browsers.iter().filter(|found| found.browser.automatic);
    let without_key = (enabled && automatic().next().is_some())
        .then(|| key_failure(dir, browsers))
        .flatten();
    for found in automatic() {
        if let Some((note, error)) = &without_key {
            failures.push(Failure {
                browser: Some(found.browser.id),
                note,
                error: error.clone(),
            });
            continue;
        }
        let result = if enabled {
            install(dir, &found.config)
        } else {
            remove(&found.config.join(EXTERNAL), None)
        };
        if let Err(err) = result {
            failures.push(Failure {
                browser: Some(found.browser.id),
                note: "browser_failed",
                error: format!("{err:#}"),
            });
        }
    }
    failures
}

/// The note and the error of a key that lets no browser be given the extension.
fn key_failure(dir: &Path, browsers: &[Found]) -> Option<(&'static str, String)> {
    let path = dir.join(SIGNING_KEY);
    if matches!(path.try_exists(), Ok(false)) {
        // A new key is another extension: the browser would delete the copy it has, unasked.
        return browsers
            .iter()
            .any(holds_a_copy)
            .then(|| ("browser_key_missing", path.display().to_string()));
    }
    signing_key(dir)
        .err()
        .map(|err| ("browser_key_damaged", format!("{err:#}")))
}

/// Whether the browser has, or may have, a copy that one of the app's entries names.
fn holds_a_copy(found: &Found) -> bool {
    app_files(&found.config.join(EXTERNAL))
        .unwrap_or_default()
        .iter()
        .filter(|path| {
            path.extension()
                .is_some_and(|extension| extension == "json")
        })
        .filter_map(|path| path.file_stem()?.to_str())
        .any(|id| {
            let copies = copies(&found.config, Some(id));
            copies.installed.is_some() || copies.unreadable
        })
}

fn install(dir: &Path, config: &Path) -> Result<()> {
    let external = config.join(EXTERNAL);
    let key = signing_key(dir)?;
    let id = key.extension_id();
    let copies = copies(config, Some(&id));
    if copies.by_hand && copies.installed.is_none() {
        // Two copies would read the same call: what the browser did not take yet goes.
        return remove(&external, None);
    }
    let package = external.join(PACKAGE);
    if !fs::read(&package).is_ok_and(|file| key.signed(&file, ARCHIVE)) {
        write(&package, &key.sign(ARCHIVE)?)?;
    }
    let path = package
        .to_str()
        .with_context(|| format!("the path is not UTF-8: {}", package.display()))?;
    let entry = format!("{id}.json");
    // After the package: the browser looks for the package when it reads this file.
    let content = json!({ "external_crx": path, "external_version": version()? });
    write(&external.join(&entry), content.to_string().as_bytes())?;
    remove(&external, Some(&entry))
}

fn write(path: &Path, content: &[u8]) -> Result<()> {
    write_if_differs(path, content)
        .map(drop)
        .with_context(|| format!("failed to write {}", path.display()))
}

/// The app's files in an `External Extensions` folder: the package, and each `.json` that names it.
fn app_files(external: &Path) -> Result<Vec<PathBuf>> {
    let entries = match fs::read_dir(external) {
        Ok(entries) => entries,
        Err(err) if err.kind() == io::ErrorKind::NotFound => return Ok(Vec::new()),
        Err(err) => {
            return Err(err).with_context(|| format!("failed to read {}", external.display()))
        }
    };
    let mut files = Vec::new();
    for entry in entries {
        let path = entry?.path();
        let ours = path.file_name().is_some_and(|name| name == PACKAGE)
            || path
                .extension()
                .is_some_and(|extension| extension == "json")
                && names_the_package(&path);
        if ours {
            files.push(path);
        }
    }
    Ok(files)
}

/// Removes the app's files, and only them: the browser uninstalls what they named at its next start.
/// With `keep`, removes only the entries of an earlier key.
fn remove(external: &Path, keep: Option<&str>) -> Result<()> {
    for path in app_files(external)? {
        let kept = keep.is_some_and(|keep| {
            path.file_name()
                .is_some_and(|name| name == keep || name == PACKAGE)
        });
        if !kept {
            fs::remove_file(&path)
                .with_context(|| format!("failed to remove {}", path.display()))?;
        }
    }
    Ok(())
}

fn names_the_package(entry: &Path) -> bool {
    read_json(entry).is_some_and(|entry| {
        entry["external_crx"]
            .as_str()
            .is_some_and(|path| Path::new(path).file_name() == Some(PACKAGE.as_ref()))
    })
}

/// The key of this computer, made at the first installation and again when it is gone and no browser
/// has a copy ([`key_failure`]). One that cannot be read is an error and is not replaced: another key
/// is another extension, and the browser would delete this one's data.
fn signing_key(dir: &Path) -> Result<Key> {
    let path = dir.join(SIGNING_KEY);
    let kept = match fs::read(&path) {
        Ok(kept) => kept,
        Err(err) if err.kind() == io::ErrorKind::NotFound => {
            let made = Key::generate()?;
            write_private(&path, &made)
                .with_context(|| format!("failed to write {}", path.display()))?;
            made
        }
        Err(err) => return Err(err).with_context(|| format!("failed to read {}", path.display())),
    };
    Key::read(&kept).with_context(|| format!("failed to read {}", path.display()))
}

/// Writes a file only the person's account reads, whole or not at all.
fn write_private(path: &Path, content: &[u8]) -> io::Result<()> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    let partial = path.with_extension("eclume-partial");
    let _ = fs::remove_file(&partial);
    let mut options = fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
    let mut file = options.open(&partial)?;
    file.write_all(content)?;
    file.sync_all()?;
    fs::rename(&partial, path)
}

fn archive() -> Result<ZipArchive<Cursor<&'static [u8]>>> {
    Ok(ZipArchive::new(Cursor::new(ARCHIVE))?)
}

fn manifest() -> Result<Value> {
    let mut archive = archive()?;
    let file = archive.by_name("manifest.json")?;
    Ok(serde_json::from_reader(file)?)
}

fn version() -> Result<String> {
    manifest()?["version"]
        .as_str()
        .map(str::to_string)
        .context("the extension has no version")
}

/// Writes the extension as a folder the person loads in the browser, which must not move after.
fn unpack(dir: &Path) -> Result<PathBuf> {
    let folder = dir.join(UNPACKED);
    let mut archive = archive()?;
    for index in 0..archive.len() {
        let mut file = archive.by_index(index)?;
        if file.is_dir() {
            continue;
        }
        let name = file
            .enclosed_name()
            .context("a file of the extension has no safe name")?;
        let mut content = Vec::new();
        file.read_to_end(&mut content)?;
        write(&folder.join(name), &content)?;
    }
    Ok(folder)
}

/// What the last run could not do. Its lock also keeps two runs from crossing.
static LAST_FAILURES: Mutex<Vec<Failure>> = Mutex::new(Vec::new());

fn folder(app: &AppHandle) -> Result<PathBuf> {
    Ok(app.path().app_data_dir()?.join(FOLDER))
}

/// The ids the extension may have: loaded by hand, and the app's copy when there is a key.
fn extension_ids(dir: &Path) -> Vec<String> {
    let own = fs::read(dir.join(SIGNING_KEY))
        .ok()
        .and_then(|kept| Key::read(&kept).ok())
        .map(|key| key.extension_id());
    std::iter::once(HAND_ID.to_string()).chain(own).collect()
}

/// The browsers that can start the app for a message of the extension. The snap's confinement lets
/// it run nothing outside itself.
fn host_configs(browsers: &[Found]) -> Vec<PathBuf> {
    browsers
        .iter()
        .filter(|found| !found.browser.in_home)
        .map(|found| found.config.clone())
        .collect()
}

/// Applies the preference. A development build writes nothing in the browsers of the person.
fn run(app: &AppHandle) {
    if cfg!(debug_assertions) {
        return;
    }
    let mut last = LAST_FAILURES.lock().unwrap_or_else(PoisonError::into_inner);
    let result = app
        .state::<AppState>()
        .browser_extension()
        .and_then(|enabled| {
            let (dir, browsers) = (folder(app)?, browsers());
            let failures = apply(&dir, &browsers, enabled);
            // After it, which makes the key the id of the app's copy comes from.
            page_calls::register(
                &host_configs(&browsers),
                &dir,
                &extension_ids(&dir),
                enabled,
            );
            Ok(failures)
        });
    *last = result.unwrap_or_else(|err| {
        vec![Failure {
            browser: None,
            note: "browser_failed",
            error: format!("{err:#}"),
        }]
    });
    for failure in last.iter() {
        log::warn!("could not install the browser extension: {}", failure.error);
    }
}

/// Runs off the startup thread and never fails the start.
pub fn install_in_background(app: AppHandle) {
    std::thread::spawn(move || run(&app));
}

/// Whether Firefox has a folder in this home, in any of the ways Linux packages it.
fn has_firefox(xdg_config_home: Option<OsString>, home: Option<OsString>) -> bool {
    let config = config_home(xdg_config_home, home.clone());
    let home = home.filter(|dir| !dir.is_empty()).map(PathBuf::from);
    config.is_some_and(|dir| dir.join("mozilla/firefox").is_dir())
        || home.is_some_and(|home| {
            [
                ".mozilla/firefox",
                "snap/firefox/common/.mozilla/firefox",
                ".var/app/org.mozilla.firefox",
            ]
            .iter()
            .any(|folder| home.join(folder).is_dir())
        })
}

fn line(browser: BrowserStatus, current: &str, enabled: bool) -> Line {
    let older = browser.version.as_deref().is_some_and(|had| had != current);
    let (state, note) = match browser.state {
        State::Off => (
            LineState::Off,
            browser.version.is_some().then_some("browser_leaving"),
        ),
        State::Pending => (LineState::Restart, Some("browser_pending")),
        State::Installed if older => (LineState::Restart, Some("browser_older")),
        State::Installed => (LineState::Installed, None),
        State::Removed => (LineState::Removed, Some("browser_removed")),
        State::Disabled => (LineState::DisabledInBrowser, Some("browser_disabled")),
        State::ByHand if enabled => (LineState::ByHand, Some("browser_by_hand")),
        State::ByHand if browser.version.is_some() => {
            (LineState::ByHand, Some("browser_by_hand_leaving"))
        }
        State::ByHand => (LineState::ByHand, Some("browser_by_hand_off")),
        State::Duplicated => (LineState::Duplicated, Some("browser_duplicated")),
        State::Manual if browser.manual == Some(Manual::Store) => {
            (LineState::Manual, Some("browser_store"))
        }
        State::Manual => (LineState::Manual, Some("browser_administrator")),
    };
    let mut line = Line::new(browser.id, state);
    line.name = Some(browser.name);
    line.note = note;
    line.version = browser.version;
    line.folder = matches!(state, LineState::Manual | LineState::Removed);
    line.page =
        (line.folder || state == LineState::DisabledInBrowser).then_some(browser.extensions_page);
    line.connect = state != LineState::Off;
    line
}

/// The integration as the window shows it: a line for each browser, and one action for all.
fn lines(
    enabled: bool,
    current: &str,
    browsers: Vec<BrowserStatus>,
    failures: &[Failure],
    firefox: bool,
) -> Report {
    // Only where a browser takes it from the app is there something to turn off.
    let automatic = browsers.iter().any(|browser| browser.manual.is_none());
    let may_lose = browsers.iter().any(|browser| browser.may_lose);
    let mut lines: Vec<Line> = browsers
        .into_iter()
        .map(|browser| {
            let failure = failures
                .iter()
                .find(|failure| failure.browser == Some(browser.id));
            let mut line = line(browser, current, enabled);
            if let Some(failure) = failure {
                line.state = LineState::Failed;
                line.note = Some(failure.note);
                line.reason = Some(failure.error.clone());
            }
            line
        })
        .collect();
    for failure in failures.iter().filter(|failure| failure.browser.is_none()) {
        let mut line = Line::new("app", LineState::Failed).note(failure.note);
        line.reason = Some(failure.error.clone());
        lines.push(line);
    }
    if firefox {
        let mut line = Line::new("firefox", LineState::Unavailable).note("firefox_not_built");
        line.name = Some("Firefox");
        lines.push(line);
    }
    if lines.is_empty() {
        lines.push(Line::new("browsers", LineState::NotFound).note("no_browser"));
    }
    let action = automatic.then_some(if enabled {
        Action::TurnOff
    } else {
        Action::TurnOn
    });
    Report {
        action,
        confirm: action == Some(Action::TurnOff) && may_lose,
        lines,
    }
}

pub fn report(app: &AppHandle) -> Result<Option<Report>> {
    let dir = folder(app)?;
    let enabled = app.state::<AppState>().browser_extension()?;
    // Without making a key: only looking changes nothing.
    let id = fs::read(dir.join(SIGNING_KEY))
        .ok()
        .and_then(|kept| Key::read(&kept).ok())
        .map(|key| key.extension_id());
    let (statuses, firefox) = if cfg!(target_os = "linux") {
        let statuses = browsers()
            .iter()
            .map(|found| browser_status(found, enabled, id.as_deref()))
            .collect();
        let firefox = has_firefox(
            std::env::var_os("XDG_CONFIG_HOME"),
            std::env::var_os("HOME"),
        );
        (statuses, firefox)
    } else {
        // Windows and macOS: the app looks for no browser; the lines say so and claim none.
        (store_only(), true)
    };
    let failures = LAST_FAILURES
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
        .clone();
    Ok(Some(lines(
        enabled,
        &version()?,
        statuses,
        &failures,
        firefox,
    )))
}

/// Saves the preference and applies it. Turned off, each browser deletes the extension with its
/// connection and the calls it did not send, at its next start.
pub fn set_enabled(app: &AppHandle, enabled: bool) -> Result<()> {
    app.state::<AppState>().set_browser_extension(enabled)?;
    run(app);
    Ok(())
}

fn to_js<T>(result: Result<T>) -> Result<T, String> {
    result.map_err(|err| format!("{err:#}"))
}

/// Unpacks the extension, shows the folder in the file manager and returns its path. The browser's
/// extensions page cannot be opened from outside the browser: the window gives its address.
#[tauri::command(async)]
pub fn browser_extension_folder(app: AppHandle) -> Result<PathBuf, String> {
    to_js(folder(&app).and_then(|dir| {
        let unpacked = unpack(&dir)?;
        app.opener()
            .open_path(unpacked.to_string_lossy(), None::<&str>)?;
        Ok(unpacked)
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::crx::extension_id;

    /// A home with these config folders, and the app's folder in it.
    fn home(name: &str, configs: &[&str]) -> (PathBuf, PathBuf, Vec<Found>) {
        let home = std::env::temp_dir().join(format!(
            "eclume-browser-extension-{name}-{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&home);
        for config in configs {
            fs::create_dir_all(home.join(config)).unwrap();
        }
        let browsers = found(None, Some(home.clone().into()));
        (home.join("app"), home, browsers)
    }

    fn files(dir: &Path) -> Vec<String> {
        let mut names: Vec<_> = fs::read_dir(dir)
            .into_iter()
            .flatten()
            .map(|entry| entry.unwrap().file_name().into_string().unwrap())
            .collect();
        names.sort();
        names
    }

    fn preferences(config: &Path, profile: &str, extensions: Value) {
        fs::create_dir_all(config.join(profile)).unwrap();
        let content = json!({ "extensions": extensions }).to_string();
        fs::write(config.join(profile).join("Preferences"), content).unwrap();
    }

    fn state(found: &Found, id: &str) -> State {
        browser_status(found, true, Some(id)).state
    }

    #[test]
    fn each_browser_found_gets_the_package_and_the_file_that_names_it() {
        let (app, home, browsers) = home(
            "install",
            &[
                ".config/microsoft-edge",
                ".config/google-chrome",
                "snap/chromium/common/chromium",
            ],
        );
        assert!(apply(&app, &browsers, true).is_empty());
        let key = signing_key(&app).unwrap();
        let entry = format!("{}.json", key.extension_id());
        for config in [".config/microsoft-edge", "snap/chromium/common/chromium"] {
            let external = home.join(config).join(EXTERNAL);
            let mut expected = vec![PACKAGE.to_string(), entry.clone()];
            expected.sort();
            assert_eq!(files(&external), expected);
            let package = external.join(PACKAGE);
            assert!(key.signed(&fs::read(&package).unwrap(), ARCHIVE));
            assert_eq!(
                read_json(&external.join(&entry)).unwrap(),
                json!({ "external_crx": package.to_str(), "external_version": version().unwrap() })
            );
        }
        // Chrome reads nothing from there, and a browser that is absent gets no folder.
        assert!(files(&home.join(".config/google-chrome")).is_empty());
        assert!(!home.join(".config/chromium").exists());
        fs::remove_dir_all(&home).unwrap();
    }

    #[test]
    fn the_host_is_for_the_hand_copy_and_the_apps_and_not_for_the_snap() {
        let (app, home, browsers) = home(
            "host",
            &[".config/google-chrome", "snap/chromium/common/chromium"],
        );
        assert_eq!(extension_ids(&app), [HAND_ID]);
        let id = signing_key(&app).unwrap().extension_id();
        assert_eq!(extension_ids(&app), [HAND_ID.to_string(), id]);
        assert_eq!(
            host_configs(&browsers),
            [home.join(".config/google-chrome")]
        );
        fs::remove_dir_all(&home).unwrap();
    }

    #[test]
    fn a_rerun_writes_nothing_and_an_older_package_is_replaced() {
        let (app, home, browsers) = home("rerun", &[".config/chromium"]);
        assert!(apply(&app, &browsers, true).is_empty());
        let external = home.join(".config/chromium").join(EXTERNAL);
        let package = external.join(PACKAGE);
        let first = fs::read(&package).unwrap();
        assert!(apply(&app, &browsers, true).is_empty());
        // A new signature would differ.
        assert_eq!(fs::read(&package).unwrap(), first);

        let key = signing_key(&app).unwrap();
        fs::write(&package, key.sign(b"an older extension").unwrap()).unwrap();
        assert!(apply(&app, &browsers, true).is_empty());
        assert!(key.signed(&fs::read(&package).unwrap(), ARCHIVE));
        fs::remove_dir_all(&home).unwrap();
    }

    #[test]
    fn only_the_files_of_the_app_are_removed() {
        let (app, home, browsers) = home("remove", &[".config/microsoft-edge"]);
        let external = home.join(".config/microsoft-edge").join(EXTERNAL);
        fs::create_dir_all(&external).unwrap();
        let other = r#"{"external_crx":"/opt/other/other.crx","external_version":"1.0"}"#;
        fs::write(external.join("other.json"), other).unwrap();
        fs::write(external.join("broken.json"), "{").unwrap();

        assert!(apply(&app, &browsers, true).is_empty());
        let first = signing_key(&app).unwrap().extension_id();
        // The app's data was lost: the entry of the first key goes, or there would be two copies.
        fs::remove_dir_all(&app).unwrap();
        assert!(apply(&app, &browsers, true).is_empty());
        let second = signing_key(&app).unwrap().extension_id();
        assert_ne!(first, second);
        assert!(!external.join(format!("{first}.json")).exists());
        assert!(external.join(format!("{second}.json")).exists());

        assert!(apply(&app, &browsers, false).is_empty());
        assert_eq!(files(&external), ["broken.json", "other.json"]);
        assert_eq!(
            fs::read_to_string(external.join("other.json")).unwrap(),
            other
        );
        // The key stays: turned on again, it is the same extension.
        assert_eq!(signing_key(&app).unwrap().extension_id(), second);
        fs::remove_dir_all(&home).unwrap();
    }

    #[test]
    fn a_copy_loaded_by_hand_is_not_joined_by_a_second_one() {
        let (app, home, browsers) = home("by-hand", &[".config/chromium"]);
        let config = home.join(".config/chromium");
        let external = config.join(EXTERNAL);
        assert!(apply(&app, &browsers, true).is_empty());
        let id = signing_key(&app).unwrap().extension_id();
        let by_hand = json!({ "location": 4, "path": "/home/a/eclume-extension" });
        preferences(
            &config,
            "Profile 1",
            json!({ "settings": { HAND_ID: by_hand } }),
        );
        assert_eq!(state(&browsers[0], &id), State::ByHand);
        assert!(apply(&app, &browsers, true).is_empty());
        assert!(files(&external).is_empty());

        // With both in the browser nothing goes: it would take calls that were not sent.
        preferences(
            &config,
            "Profile 1",
            json!({ "settings": {
                HAND_ID: by_hand,
                id.as_str(): { "location": 2, "manifest": { "version": "0.1.0" } },
            } }),
        );
        assert!(apply(&app, &browsers, true).is_empty());
        assert_eq!(files(&external).len(), 2);
        assert_eq!(state(&browsers[0], &id), State::Duplicated);
        fs::remove_dir_all(&home).unwrap();
    }

    #[test]
    fn the_state_is_what_the_profiles_say() {
        let (_, home, browsers) = home(
            "state",
            &[".config/microsoft-edge", ".config/google-chrome"],
        );
        let [edge, chrome] = browsers.as_slice() else {
            panic!("two browsers");
        };
        let id = "a".repeat(32);
        assert_eq!(state(edge, &id), State::Pending);

        preferences(
            &edge.config,
            "Default",
            json!({ "settings": { id.as_str(): {} }, "external_uninstalls": [id] }),
        );
        assert_eq!(state(edge, &id), State::Removed);

        preferences(
            &edge.config,
            "Profile 1",
            json!({ "settings": { id.as_str(): { "location": 2, "manifest": { "version": "0.1.2" } } } }),
        );
        let status = browser_status(edge, true, Some(&id));
        assert_eq!(status.state, State::Installed);
        assert_eq!(status.version.as_deref(), Some("0.1.2"));
        assert_eq!(browser_status(edge, false, Some(&id)).state, State::Off);

        let status = browser_status(chrome, true, Some(&id));
        assert_eq!(status.state, State::Manual);
        assert_eq!(status.manual, Some(Manual::Administrator));
        assert_eq!(
            serde_json::to_value(&status).unwrap(),
            json!({
                "id": "chrome",
                "name": "Google Chrome",
                "extensions_page": "chrome://extensions",
                "state": "manual",
                "version": null,
                "manual": "administrator",
            })
        );
        fs::remove_dir_all(&home).unwrap();
    }

    #[test]
    fn a_failure_keeps_the_key_and_does_not_stop_the_other_browsers() {
        let (app, home, browsers) =
            home("failure", &[".config/microsoft-edge", ".config/chromium"]);
        fs::write(home.join(".config/microsoft-edge").join(EXTERNAL), "a file").unwrap();
        let failures = apply(&app, &browsers, true);
        let failed: Vec<_> = failures.iter().map(|failure| failure.browser).collect();
        assert_eq!(failed, [Some("edge")]);
        assert_eq!(
            files(&home.join(".config/chromium").join(EXTERNAL)).len(),
            2
        );

        fs::write(app.join(SIGNING_KEY), "damaged").unwrap();
        assert!(!apply(&app, &browsers, true).is_empty());
        assert_eq!(
            fs::read_to_string(app.join(SIGNING_KEY)).unwrap(),
            "damaged"
        );
        fs::remove_dir_all(&home).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn only_the_person_reads_the_key() {
        use std::os::unix::fs::PermissionsExt;
        let (app, home, _) = home("private", &[]);
        signing_key(&app).unwrap();
        let mode = fs::metadata(app.join(SIGNING_KEY))
            .unwrap()
            .permissions()
            .mode();
        assert_eq!(mode & 0o777, 0o600);
        fs::remove_dir_all(&home).unwrap();
    }

    #[test]
    fn the_unpacked_copy_is_updated_only_where_the_person_made_one() {
        let (app, home, browsers) = home("unpacked", &[".config/google-chrome"]);
        assert!(apply(&app, &browsers, true).is_empty());
        assert!(!app.exists());

        let folder = unpack(&app).unwrap();
        let written = folder.join("manifest.json");
        assert_eq!(read_json(&written).unwrap(), manifest().unwrap());
        fs::write(&written, "{}").unwrap();
        assert!(apply(&app, &browsers, false).is_empty());
        assert_eq!(read_json(&written).unwrap(), manifest().unwrap());
        fs::remove_dir_all(&home).unwrap();
    }

    #[test]
    fn the_package_is_the_one_the_web_serves_and_has_the_id_of_a_hand_copy() {
        let web = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../web/public/packages/eclume-extension.zip");
        if web.exists() {
            assert!(
                fs::read(&web).unwrap() == ARCHIVE,
                "run npm --prefix web run pack:extension"
            );
        }
        let manifest = manifest().unwrap();
        let mut bits = 0u32;
        let mut held = 0;
        let mut public_key = Vec::new();
        for letter in manifest["key"]
            .as_str()
            .unwrap()
            .trim_end_matches('=')
            .bytes()
        {
            let alphabet = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
            let value = alphabet.iter().position(|known| *known == letter).unwrap();
            bits = (bits << 6) | u32::try_from(value).unwrap();
            held += 6;
            if held >= 8 {
                held -= 8;
                public_key.push((bits >> held) as u8);
            }
        }
        assert_eq!(extension_id(&public_key), HAND_ID);
    }

    fn report_of(app: &Path, browsers: &[Found], enabled: bool) -> Report {
        let id = signing_key(app).unwrap().extension_id();
        let statuses = browsers
            .iter()
            .map(|found| browser_status(found, enabled, Some(&id)))
            .collect();
        lines(enabled, &version().unwrap(), statuses, &[], false)
    }

    #[test]
    fn off_stays_off_after_an_update_and_on_installs_at_once() {
        let (app, home, browsers) = home("toggle", &[".config/chromium"]);
        let config = home.join(".config/chromium");
        let external = config.join(EXTERNAL);
        assert!(apply(&app, &browsers, true).is_empty());
        let id = signing_key(&app).unwrap().extension_id();
        preferences(
            &config,
            "Default",
            json!({ "settings": { id.as_str(): { "manifest": { "version": "0.0.1" } } } }),
        );
        let report = report_of(&app, &browsers, true);
        assert_eq!(report.action, Some(Action::TurnOff));
        assert!(report.confirm);
        assert_eq!(report.lines[0].state, LineState::Restart);
        assert_eq!(report.lines[0].note, Some("browser_older"));

        assert!(apply(&app, &browsers, false).is_empty());
        // The start of a later version of the app writes nothing.
        assert!(apply(&app, &browsers, false).is_empty());
        assert!(files(&external).is_empty());
        let report = report_of(&app, &browsers, false);
        assert_eq!(report.action, Some(Action::TurnOn));
        assert!(!report.confirm);
        assert_eq!(report.lines[0].state, LineState::Off);
        assert_eq!(report.lines[0].note, Some("browser_leaving"));

        assert!(apply(&app, &browsers, true).is_empty());
        assert_eq!(files(&external).len(), 2);
        fs::remove_dir_all(&home).unwrap();
    }

    #[test]
    fn a_browser_by_hand_has_nothing_to_turn_off_and_firefox_is_not_available() {
        let (app, home, browsers) = home("manual", &[".config/google-chrome"]);
        let report = report_of(&app, &browsers, true);
        assert_eq!(report.action, None);
        assert_eq!(report.lines[0].state, LineState::Manual);
        assert!(report.lines[0].folder && report.lines[0].connect);

        assert!(!has_firefox(None, Some(home.clone().into())));
        fs::create_dir_all(home.join("snap/firefox/common/.mozilla/firefox")).unwrap();
        assert!(has_firefox(None, Some(home.clone().into())));
        let report = lines(true, "1.0", Vec::new(), &[], true);
        assert_eq!(report.lines[0].state, LineState::Unavailable);
        assert!(!report.lines[0].connect);
        let report = lines(true, "1.0", Vec::new(), &[], false);
        assert_eq!(report.lines[0].state, LineState::NotFound);
        fs::remove_dir_all(&home).unwrap();
    }

    #[test]
    fn a_failure_is_said_on_the_line_of_its_browser() {
        let (app, home, browsers) = home("failed-line", &[".config/chromium"]);
        fs::write(home.join(".config/chromium").join(EXTERNAL), "a file").unwrap();
        let failures = apply(&app, &browsers, true);
        let statuses = vec![browser_status(&browsers[0], true, None)];
        let report = lines(true, "1.0", statuses, &failures, false);
        assert_eq!(report.lines[0].state, LineState::Failed);
        assert!(report.lines[0].reason.is_some());
        assert_eq!(report.lines[0].note, Some("browser_failed"));
        fs::remove_dir_all(&home).unwrap();
    }

    #[test]
    fn a_copy_loaded_by_hand_is_still_said_when_off_and_loses_nothing() {
        let (app, home, browsers) = home("by-hand-off", &[".config/chromium"]);
        let config = home.join(".config/chromium");
        let by_hand = json!({ "location": 4 });
        preferences(
            &config,
            "Default",
            json!({ "settings": { HAND_ID: by_hand } }),
        );
        for enabled in [true, false] {
            let report = report_of(&app, &browsers, enabled);
            assert_eq!(report.lines[0].state, LineState::ByHand);
            assert!(!report.confirm);
        }
        let report = report_of(&app, &browsers, false);
        assert_eq!(report.lines[0].note, Some("browser_by_hand_off"));

        let id = signing_key(&app).unwrap().extension_id();
        preferences(
            &config,
            "Default",
            json!({ "settings": {
                HAND_ID: by_hand,
                id.as_str(): { "manifest": { "version": "0.0.1" } },
            } }),
        );
        assert!(report_of(&app, &browsers, true).confirm);
        let report = report_of(&app, &browsers, false);
        assert_eq!(report.lines[0].state, LineState::ByHand);
        assert_eq!(report.lines[0].note, Some("browser_by_hand_leaving"));
        fs::remove_dir_all(&home).unwrap();
    }

    #[test]
    fn a_copy_turned_off_in_the_browser_is_not_called_installed() {
        let (app, home, browsers) = home("disabled", &[".config/chromium"]);
        let config = home.join(".config/chromium");
        let id = signing_key(&app).unwrap().extension_id();
        // Nothing of the app's in the profile: nothing to lose, nothing to ask.
        assert!(!report_of(&app, &browsers, true).confirm);
        for off in [
            json!({ "disable_reasons": [1] }),
            json!({ "disable_reasons": 8192 }),
            json!({ "state": 0 }),
        ] {
            let mut settings = off;
            settings["manifest"] = json!({ "version": version().unwrap() });
            preferences(
                &config,
                "Default",
                json!({ "settings": { id.as_str(): settings } }),
            );
            let report = report_of(&app, &browsers, true);
            assert_eq!(report.lines[0].state, LineState::DisabledInBrowser);
            assert_eq!(report.lines[0].page, Some("chrome://extensions"));
            assert!(!report.lines[0].folder);
            assert!(report.confirm);
        }
        // On in another profile: it is running there.
        preferences(
            &config,
            "Profile 1",
            json!({ "settings": { id.as_str(): { "manifest": { "version": version().unwrap() } } } }),
        );
        assert_eq!(
            report_of(&app, &browsers, true).lines[0].state,
            LineState::Installed
        );

        // A profile that cannot be read may hold calls: ask.
        fs::remove_dir_all(config.join("Profile 1")).unwrap();
        fs::write(config.join("Default/Preferences"), "{").unwrap();
        assert!(report_of(&app, &browsers, true).confirm);
        fs::remove_dir_all(&home).unwrap();
    }

    /// The app installed the extension in Chromium and the browser took it.
    fn taken_by_chromium(name: &str) -> (PathBuf, PathBuf, Vec<Found>, String) {
        let (app, home, browsers) = home(name, &[".config/chromium"]);
        assert!(apply(&app, &browsers, true).is_empty());
        let id = signing_key(&app).unwrap().extension_id();
        preferences(
            &browsers[0].config,
            "Default",
            json!({ "settings": { id.as_str(): { "manifest": { "version": version().unwrap() } } } }),
        );
        (app, home, browsers, id)
    }

    /// What the tab says after the app applies the preference, with the key as it is on disk.
    fn after_a_start(app: &Path, browsers: &[Found]) -> Report {
        let failures = apply(app, browsers, true);
        let id = fs::read(app.join(SIGNING_KEY))
            .ok()
            .and_then(|kept| Key::read(&kept).ok())
            .map(|key| key.extension_id());
        let statuses = browsers
            .iter()
            .map(|found| browser_status(found, true, id.as_deref()))
            .collect();
        lines(true, &version().unwrap(), statuses, &failures, false)
    }

    /// Asks before turning off, says why it failed, and touches neither the files nor the key.
    fn assert_kept(app: &Path, browsers: &[Found], note: &str) {
        let external = browsers[0].config.join(EXTERNAL);
        let before = files(&external);
        let report = after_a_start(app, browsers);
        assert_eq!(files(&external), before);
        assert!(report.confirm, "turning off would delete without asking");
        assert_eq!(report.lines[0].state, LineState::Failed);
        assert_eq!(report.lines[0].note, Some(note));
        assert!(report.lines[0].reason.is_some());
    }

    #[test]
    fn a_damaged_key_asks_before_turning_off_and_is_not_replaced() {
        for (name, length) in [("empty-key", 0), ("cut-key", 40)] {
            let (app, home, browsers, _) = taken_by_chromium(name);
            let mut damaged = fs::read(app.join(SIGNING_KEY)).unwrap();
            damaged.truncate(length);
            fs::write(app.join(SIGNING_KEY), &damaged).unwrap();
            assert_kept(&app, &browsers, "browser_key_damaged");
            assert_eq!(fs::read(app.join(SIGNING_KEY)).unwrap(), damaged);
            // Confirmed, it turns off without the key.
            assert!(apply(&app, &browsers, false).is_empty());
            assert!(files(&browsers[0].config.join(EXTERNAL)).is_empty());
            fs::remove_dir_all(&home).unwrap();
        }
    }

    #[cfg(unix)]
    #[test]
    fn a_key_that_cannot_be_opened_asks_before_turning_off() {
        use std::os::unix::fs::PermissionsExt;
        let (app, home, browsers, id) = taken_by_chromium("closed-key");
        let key = app.join(SIGNING_KEY);
        fs::set_permissions(&key, fs::Permissions::from_mode(0o000)).unwrap();
        assert_kept(&app, &browsers, "browser_key_damaged");
        fs::set_permissions(&key, fs::Permissions::from_mode(0o600)).unwrap();
        assert_eq!(signing_key(&app).unwrap().extension_id(), id);
        fs::remove_dir_all(&home).unwrap();
    }

    #[test]
    fn a_missing_key_does_not_replace_the_copy_the_browser_has() {
        let (app, home, browsers, id) = taken_by_chromium("missing-key");
        fs::remove_file(app.join(SIGNING_KEY)).unwrap();
        assert_kept(&app, &browsers, "browser_key_missing");
        assert!(!app.join(SIGNING_KEY).exists());
        // Turned off, which was asked, and on again: a new extension.
        assert!(apply(&app, &browsers, false).is_empty());
        assert!(apply(&app, &browsers, true).is_empty());
        assert_ne!(signing_key(&app).unwrap().extension_id(), id);
        assert_eq!(files(&browsers[0].config.join(EXTERNAL)).len(), 2);
        fs::remove_dir_all(&home).unwrap();
    }
}
