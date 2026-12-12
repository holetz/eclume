//! First start after the app identifier changed from `br.com.eloysekonell.eclume` to
//! `io.github.holetz.eclume` (holetz/eclume#247): moves the old config and data folders to the
//! new ones, then rewrites the absolute paths stored inside them (`ca_path` in `config.json`,
//! each recording's `path` in `queue.sqlite`), which a plain copy would leave pointing at the old
//! folders.
//!
//! The old folders are the siblings of the new ones named by the old identifier, so the same code
//! covers every platform's layout: Linux keeps config (`~/.config`) and data (`~/.local/share`)
//! apart, while Windows and macOS keep both in one folder.

use std::path::{Path, PathBuf};

use anyhow::{Context, Result};
use eclume_recorder::queue::Queue;

/// The identifier of 0.5.x and earlier.
pub const OLD_IDENTIFIER: &str = "br.com.eloysekonell.eclume";

/// What a run did, for the log (logging starts after the migration).
#[derive(Debug, Default, PartialEq, Eq)]
pub struct Report {
    /// `(from, to)` of each folder moved.
    pub moved: Vec<(PathBuf, PathBuf)>,
    pub ca_path_rewritten: bool,
    pub queue_rows_rewritten: usize,
}

/// The old folder beside `new`: same parent, old identifier.
fn old_sibling(new: &Path) -> Option<PathBuf> {
    Some(new.parent()?.join(OLD_IDENTIFIER))
}

/// A folder that does not exist, or exists empty (a fresh start created it), can be replaced.
fn is_free(dir: &Path) -> bool {
    match std::fs::read_dir(dir) {
        Ok(mut entries) => entries.next().is_none(),
        Err(err) => err.kind() == std::io::ErrorKind::NotFound,
    }
}

fn move_dir(old: &Path, new: &Path) -> Result<bool> {
    if !old.is_dir() || !is_free(new) {
        return Ok(false);
    }
    if new.is_dir() {
        std::fs::remove_dir(new).with_context(|| format!("failed to clear {}", new.display()))?;
    }
    if let Some(parent) = new.parent() {
        std::fs::create_dir_all(parent)
            .with_context(|| format!("failed to create {}", parent.display()))?;
    }
    std::fs::rename(old, new)
        .with_context(|| format!("failed to move {} to {}", old.display(), new.display()))?;
    Ok(true)
}

/// `path` re-rooted from `from` to `to`, when it is inside `from`.
fn rebase(path: &Path, from: &Path, to: &Path) -> Option<PathBuf> {
    path.strip_prefix(from).ok().map(|rest| to.join(rest))
}

/// Rewrites `ca_path` of `config.json` when it points into the old config folder. Only that key
/// is touched, so fields this version does not know survive.
fn rewrite_ca_path(config_file: &Path, old_config: &Path, new_config: &Path) -> Result<bool> {
    let Ok(text) = std::fs::read_to_string(config_file) else {
        return Ok(false);
    };
    let Ok(mut json) = serde_json::from_str::<serde_json::Value>(&text) else {
        return Ok(false);
    };
    let Some(current) = json.get("ca_path").and_then(|v| v.as_str()) else {
        return Ok(false);
    };
    let Some(rebased) = rebase(Path::new(current), old_config, new_config) else {
        return Ok(false);
    };
    json["ca_path"] = serde_json::Value::String(rebased.to_string_lossy().into_owned());
    let tmp = config_file.with_extension("json.migrating");
    std::fs::write(&tmp, serde_json::to_vec_pretty(&json)?)
        .with_context(|| format!("failed to write {}", tmp.display()))?;
    std::fs::rename(&tmp, config_file)
        .with_context(|| format!("failed to replace {}", config_file.display()))?;
    Ok(true)
}

/// Moves the old identifier's folders to `new_config` and `new_data` when the new ones do not
/// hold anything yet, and fixes the paths inside. Nothing happens on a fresh install or after the
/// first run (the old folders are gone). Call it before anything creates the new folders.
pub fn migrate(new_config: &Path, new_data: &Path) -> Result<Report> {
    let mut report = Report::default();
    let (Some(old_config), Some(old_data)) = (old_sibling(new_config), old_sibling(new_data))
    else {
        return Ok(report);
    };
    // Windows and macOS: config and data are one folder, moved once.
    let mut pairs = vec![(old_config.clone(), new_config.to_path_buf())];
    if new_config != new_data {
        pairs.push((old_data.clone(), new_data.to_path_buf()));
    }
    for (old, new) in pairs {
        if move_dir(&old, &new)? {
            report.moved.push((old, new));
        }
    }
    if report.moved.is_empty() {
        return Ok(report);
    }
    report.ca_path_rewritten =
        rewrite_ca_path(&new_config.join("config.json"), &old_config, new_config)?;
    let queue_file = new_data.join("queue.sqlite");
    if queue_file.is_file() {
        report.queue_rows_rewritten =
            Queue::open(&queue_file)?.rebase_paths(&old_data, new_data)?;
    }
    Ok(report)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn scratch(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("eclume-legacy-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn seed(config: &Path, data: &Path) {
        std::fs::create_dir_all(config).unwrap();
        std::fs::create_dir_all(data.join("gravacoes")).unwrap();
        let ca = config.join("servidor-ca.pem");
        std::fs::write(&ca, "pem").unwrap();
        std::fs::write(
            config.join("config.json"),
            serde_json::json!({"ca_path": ca, "future_field": 7}).to_string(),
        )
        .unwrap();
        std::fs::write(data.join("gravacoes").join("a.ogg"), "ogg").unwrap();
        let queue = Queue::open(&data.join("queue.sqlite")).unwrap();
        queue
            .begin("a", &data.join("gravacoes").join("a.ogg"), 1)
            .unwrap();
    }

    fn assert_migrated(new_config: &Path, new_data: &Path, report: &Report) {
        assert!(!report.moved.is_empty());
        assert!(report.ca_path_rewritten);
        assert_eq!(report.queue_rows_rewritten, 1);
        let json: serde_json::Value =
            serde_json::from_str(&std::fs::read_to_string(new_config.join("config.json")).unwrap())
                .unwrap();
        let ca = PathBuf::from(json["ca_path"].as_str().unwrap());
        assert_eq!(ca, new_config.join("servidor-ca.pem"));
        assert!(crate::account::is_pinned(new_config, Some(&ca)));
        assert!(ca.is_file());
        assert_eq!(json["future_field"], 7);
        let queue = Queue::open(&new_data.join("queue.sqlite")).unwrap();
        let rec = queue.get("a").unwrap().unwrap();
        assert_eq!(rec.path, new_data.join("gravacoes").join("a.ogg"));
        assert!(rec.path.is_file());
    }

    #[test]
    fn linux_layout_moves_config_and_data_apart() {
        let root = scratch("linux");
        let (old_c, old_d) = (
            root.join(".config").join(OLD_IDENTIFIER),
            root.join("share").join(OLD_IDENTIFIER),
        );
        let (new_c, new_d) = (
            root.join(".config").join("io.github.holetz.eclume"),
            root.join("share").join("io.github.holetz.eclume"),
        );
        seed(&old_c, &old_d);
        let report = migrate(&new_c, &new_d).unwrap();
        assert_eq!(report.moved.len(), 2);
        assert_migrated(&new_c, &new_d, &report);
        assert!(!old_c.exists() && !old_d.exists());
        assert_eq!(migrate(&new_c, &new_d).unwrap(), Report::default());
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn windows_and_macos_layout_moves_the_one_shared_folder() {
        let root = scratch("shared");
        let old = root.join("Roaming").join(OLD_IDENTIFIER);
        let new = root.join("Roaming").join("io.github.holetz.eclume");
        seed(&old, &old);
        let report = migrate(&new, &new).unwrap();
        assert_eq!(report.moved.len(), 1);
        assert_migrated(&new, &new, &report);
        assert!(!old.exists());
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn leaves_everything_when_the_new_folders_already_hold_data() {
        let root = scratch("occupied");
        let old = root.join(OLD_IDENTIFIER);
        let new = root.join("io.github.holetz.eclume");
        seed(&old, &old);
        std::fs::create_dir_all(&new).unwrap();
        std::fs::write(new.join("config.json"), "{}").unwrap();
        assert_eq!(migrate(&new, &new).unwrap(), Report::default());
        assert!(old.join("queue.sqlite").is_file());
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn replaces_an_empty_new_folder_and_keeps_a_manual_ca_outside_the_old_folder() {
        let root = scratch("empty-new");
        let old = root.join(OLD_IDENTIFIER);
        let new = root.join("io.github.holetz.eclume");
        std::fs::create_dir_all(&old).unwrap();
        std::fs::create_dir_all(&new).unwrap();
        std::fs::write(
            old.join("config.json"),
            serde_json::json!({"ca_path": "/etc/ssl/custom.pem"}).to_string(),
        )
        .unwrap();
        let report = migrate(&new, &new).unwrap();
        assert_eq!(report.moved.len(), 1);
        assert!(!report.ca_path_rewritten);
        assert!(new.join("config.json").is_file());
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn fresh_install_does_nothing() {
        let root = scratch("fresh");
        let new = root.join("io.github.holetz.eclume");
        assert_eq!(migrate(&new, &new).unwrap(), Report::default());
        assert!(!new.exists());
        std::fs::remove_dir_all(root).unwrap();
    }
}
