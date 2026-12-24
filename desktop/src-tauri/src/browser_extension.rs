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

use anyhow::{bail, Context, Result};
use serde::Serialize;
use serde_json::{json, Value};
use tauri::{AppHandle, Manager};
use tauri_plugin_opener::OpenerExt;
use zip::ZipArchive;

use crate::crx::Key;
use crate::opencode_plugin::{config_home, write_if_differs};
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
}

#[derive(Debug, Serialize)]
pub struct Status {
    enabled: bool,
    /// The version this app carries.
    version: String,
    /// The unpacked copy, once [`browser_extension_folder`] made it.
    folder: Option<PathBuf>,
    /// What the last installation could not do.
    error: Option<String>,
    browsers: Vec<BrowserStatus>,
}

/// What the profiles of a browser say of the extension.
#[derive(Default)]
struct Copies {
    by_hand: bool,
    installed: Option<String>,
    removed: bool,
}

fn copies(config: &Path, id: Option<&str>) -> Copies {
    let mut copies = Copies::default();
    for profile in fs::read_dir(config).into_iter().flatten().flatten() {
        let Some(preferences) = read_json(&profile.path().join("Preferences")) else {
            continue;
        };
        let extensions = &preferences["extensions"];
        copies.by_hand |= extensions["settings"][HAND_ID]["location"] == LOADED_FROM_FOLDER;
        let Some(id) = id else {
            continue;
        };
        if let Some(version) = extensions["settings"][id]["manifest"]["version"].as_str() {
            copies.installed = Some(version.to_string());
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
    let state = if automatic && !enabled {
        State::Off
    } else if copies.by_hand && copies.installed.is_some() {
        State::Duplicated
    } else if copies.by_hand {
        State::ByHand
    } else if !automatic {
        State::Manual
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
        })
        .collect()
}

/// Installs, updates or removes the extension in each browser that takes it, and brings the unpacked
/// copy up to date if the person has one. A browser that fails does not stop the others.
fn apply(dir: &Path, browsers: &[Found], enabled: bool) -> Result<()> {
    let mut failures = Vec::new();
    if dir.join(UNPACKED).is_dir() {
        if let Err(err) = unpack(dir) {
            failures.push(format!("{err:#}"));
        }
    }
    for found in browsers.iter().filter(|found| found.browser.automatic) {
        let result = if enabled {
            install(dir, &found.config)
        } else {
            remove(&found.config.join(EXTERNAL), None)
        };
        if let Err(err) = result {
            failures.push(format!("{}: {err:#}", found.browser.name));
        }
    }
    if !failures.is_empty() {
        bail!("{}", failures.join("; "));
    }
    Ok(())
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

/// Removes the app's files, and only them: the browser uninstalls what they named at its next start.
/// With `keep`, removes only the entries of an earlier key.
fn remove(external: &Path, keep: Option<&str>) -> Result<()> {
    let entries = match fs::read_dir(external) {
        Ok(entries) => entries,
        Err(err) if err.kind() == io::ErrorKind::NotFound => return Ok(()),
        Err(err) => {
            return Err(err).with_context(|| format!("failed to read {}", external.display()))
        }
    };
    for entry in entries {
        let entry = entry?;
        let name = entry.file_name();
        let ours = if name == PACKAGE {
            keep.is_none()
        } else {
            name.to_str()
                .is_some_and(|name| name.ends_with(".json") && Some(name) != keep)
                && names_the_package(&entry.path())
        };
        if ours {
            fs::remove_file(entry.path())
                .with_context(|| format!("failed to remove {}", entry.path().display()))?;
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

/// The key of this computer, made at the first installation. One that cannot be read is an error and
/// is not replaced: another key is another extension, and the browser would delete this one's data.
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
static LAST_ERROR: Mutex<Option<String>> = Mutex::new(None);

fn folder(app: &AppHandle) -> Result<PathBuf> {
    Ok(app.path().app_data_dir()?.join(FOLDER))
}

/// Applies the preference. A development build writes nothing in the browsers of the person.
fn run(app: &AppHandle) {
    if cfg!(debug_assertions) {
        return;
    }
    let mut last_error = LAST_ERROR.lock().unwrap_or_else(PoisonError::into_inner);
    let result = app
        .state::<AppState>()
        .browser_extension()
        .and_then(|enabled| apply(&folder(app)?, &browsers(), enabled));
    *last_error = result.err().map(|err| format!("{err:#}"));
    if let Some(err) = last_error.as_deref() {
        log::warn!("could not install the browser extension: {err}");
    }
}

/// Runs off the startup thread and never fails the start.
pub fn install_in_background(app: AppHandle) {
    std::thread::spawn(move || run(&app));
}

fn status(app: &AppHandle) -> Result<Status> {
    let dir = folder(app)?;
    let enabled = app.state::<AppState>().browser_extension()?;
    // Without making a key: only looking changes nothing.
    let id = fs::read(dir.join(SIGNING_KEY))
        .ok()
        .and_then(|kept| Key::read(&kept).ok())
        .map(|key| key.extension_id());
    let unpacked = dir.join(UNPACKED);
    Ok(Status {
        enabled,
        version: version()?,
        folder: unpacked.is_dir().then_some(unpacked),
        error: LAST_ERROR
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .clone(),
        browsers: if cfg!(target_os = "linux") {
            browsers()
                .iter()
                .map(|found| browser_status(found, enabled, id.as_deref()))
                .collect()
        } else {
            store_only()
        },
    })
}

fn to_js<T>(result: Result<T>) -> Result<T, String> {
    result.map_err(|err| format!("{err:#}"))
}

#[tauri::command(async)]
pub fn browser_extension_status(app: AppHandle) -> Result<Status, String> {
    to_js(status(&app))
}

/// Saves the preference and applies it. Turned off, each browser deletes the extension with its
/// connection and the calls it did not send, at its next start.
#[tauri::command(async)]
pub fn set_browser_extension(app: AppHandle, enabled: bool) -> Result<Status, String> {
    to_js(app.state::<AppState>().set_browser_extension(enabled))?;
    run(&app);
    to_js(status(&app))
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
        apply(&app, &browsers, true).unwrap();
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
    fn a_rerun_writes_nothing_and_an_older_package_is_replaced() {
        let (app, home, browsers) = home("rerun", &[".config/chromium"]);
        apply(&app, &browsers, true).unwrap();
        let external = home.join(".config/chromium").join(EXTERNAL);
        let package = external.join(PACKAGE);
        let first = fs::read(&package).unwrap();
        apply(&app, &browsers, true).unwrap();
        // A new signature would differ.
        assert_eq!(fs::read(&package).unwrap(), first);

        let key = signing_key(&app).unwrap();
        fs::write(&package, key.sign(b"an older extension").unwrap()).unwrap();
        apply(&app, &browsers, true).unwrap();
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

        apply(&app, &browsers, true).unwrap();
        let first = signing_key(&app).unwrap().extension_id();
        // The app's data was lost: the entry of the first key goes, or there would be two copies.
        fs::remove_dir_all(&app).unwrap();
        apply(&app, &browsers, true).unwrap();
        let second = signing_key(&app).unwrap().extension_id();
        assert_ne!(first, second);
        assert!(!external.join(format!("{first}.json")).exists());
        assert!(external.join(format!("{second}.json")).exists());

        apply(&app, &browsers, false).unwrap();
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
        apply(&app, &browsers, true).unwrap();
        let id = signing_key(&app).unwrap().extension_id();
        let by_hand = json!({ "location": 4, "path": "/home/a/eclume-extension" });
        preferences(
            &config,
            "Profile 1",
            json!({ "settings": { HAND_ID: by_hand } }),
        );
        assert_eq!(state(&browsers[0], &id), State::ByHand);
        apply(&app, &browsers, true).unwrap();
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
        apply(&app, &browsers, true).unwrap();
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
        let error = apply(&app, &browsers, true).unwrap_err().to_string();
        assert!(error.starts_with("Microsoft Edge: "), "{error}");
        assert!(!error.contains("Chromium"), "{error}");
        assert_eq!(
            files(&home.join(".config/chromium").join(EXTERNAL)).len(),
            2
        );

        fs::write(app.join(SIGNING_KEY), "damaged").unwrap();
        assert!(apply(&app, &browsers, true).is_err());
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
        apply(&app, &browsers, true).unwrap();
        assert!(!app.exists());

        let folder = unpack(&app).unwrap();
        let written = folder.join("manifest.json");
        assert_eq!(read_json(&written).unwrap(), manifest().unwrap());
        fs::write(&written, "{}").unwrap();
        apply(&app, &browsers, false).unwrap();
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
}
