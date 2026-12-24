//! Installs the OpenCode Desktop dictation plugin (`desktop/opencode-plugin/`): at startup, when the
//! person has an OpenCode config folder, the app writes the plugin's files into
//! `<opencode config>/plugins/eclume-dictation/`, where OpenCode Desktop discovers GUI plugins, with
//! a `config.js` naming this executable (the plugin runs it as `--dictate-stdin`). OpenCode asks the
//! person to approve the plugin once per content hash, so a file is rewritten only when its content
//! differs. Without an OpenCode config folder nothing is written. Contract:
//! `docs/standards/code/desktop-interface.md` §The OpenCode plugin.

use std::ffi::OsString;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};

use anyhow::{Context, Result};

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

/// Writes the plugin off the startup thread. A development build skips it: it would point the
/// plugin at the `target/` binary, as autostart would.
pub fn install_in_background() {
    if cfg!(debug_assertions) {
        return;
    }
    std::thread::spawn(|| {
        let Some(config_dir) = opencode_config_dir(
            std::env::var_os("XDG_CONFIG_HOME"),
            std::env::var_os("HOME").or_else(|| std::env::var_os("USERPROFILE")),
        ) else {
            return;
        };
        let Some(binary) = binary() else {
            return;
        };
        match install(&config_dir, &binary) {
            Ok(Installed::Written(count)) => {
                log::info!("wrote {count} file(s) of the OpenCode dictation plugin")
            }
            Ok(Installed::Unchanged | Installed::NoOpenCode) => {}
            Err(err) => log::warn!("could not install the OpenCode dictation plugin: {err:#}"),
        }
    });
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

/// The executable the plugin should run: an AppImage's own path (`$APPIMAGE`), since the mounted
/// `current_exe` changes on every start and would ask for a new approval each time.
fn binary() -> Option<PathBuf> {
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
    let dir = config_dir.join("plugins").join(PLUGIN_DIR);
    let config = config_js(binary)?;
    let mut written = 0;
    for (name, content) in FILES
        .iter()
        .copied()
        .chain([("config.js", config.as_str())])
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
        "// Written by the eclume desktop app at startup: the executable the plugin runs.\n\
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
}
