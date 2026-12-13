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

/// Written inside the first old folder before anything moves and removed only after the path
/// fixes succeeded. While it exists (in an old or a new folder) a run is unfinished: the next start
/// resumes it, even when the first attempt let the app create fresh state in the new folders.
const PENDING: &str = "legacy-migration.pending";

const SIDELINE_SUFFIX: &str = ".pre-migration";

/// True for `<name>.pre-migration` and the numbered `<name>.pre-migration.<n>` copies.
fn is_set_aside(name: &str) -> bool {
    match name.rsplit_once(SIDELINE_SUFFIX) {
        Some((_, "")) => true,
        Some((_, rest)) => rest
            .strip_prefix('.')
            .is_some_and(|n| !n.is_empty() && n.bytes().all(|b| b.is_ascii_digit())),
        None => false,
    }
}

/// Sets `path` aside as `<name>.pre-migration`, or `.pre-migration.1`, `.2`, ... when one exists:
/// an earlier set-aside file holds rows recorded between failed starts and is never deleted.
fn sideline(path: &Path) -> Result<()> {
    let name = path.file_name().unwrap_or_default().to_os_string();
    let candidate = |n: u32| {
        let mut full = name.clone();
        full.push(SIDELINE_SUFFIX);
        if n > 0 {
            full.push(format!(".{n}"));
        }
        path.with_file_name(full)
    };
    let target = (0..)
        .map(candidate)
        .find(|t| std::fs::symlink_metadata(t).is_err())
        .expect("an unbounded range always yields a free name");
    std::fs::rename(path, &target)
        .with_context(|| format!("failed to set {} aside", path.display()))
}

/// Resumes a move into a folder the app already started to use: each entry of `old` goes in, an
/// existing entry of `new` is set aside (folders merge). The queue's `queue.sqlite*` files travel
/// together, so a fresh write-ahead log never meets the old database.
fn merge_dir(old: &Path, new: &Path) -> Result<()> {
    std::fs::create_dir_all(new).with_context(|| format!("failed to create {}", new.display()))?;
    if old.join("queue.sqlite").is_file() {
        for entry in std::fs::read_dir(new)? {
            let entry = entry?;
            let file_name = entry.file_name().to_string_lossy().into_owned();
            if file_name.starts_with("queue.sqlite") && !is_set_aside(&file_name) {
                sideline(&entry.path())?;
            }
        }
    }
    for entry in std::fs::read_dir(old)? {
        let entry = entry?;
        if entry.file_name() == PENDING {
            continue;
        }
        let (src, dst) = (entry.path(), new.join(entry.file_name()));
        if !dst.exists() {
            std::fs::rename(&src, &dst).with_context(|| {
                format!("failed to move {} to {}", src.display(), dst.display())
            })?;
        } else if src.is_dir() && dst.is_dir() {
            merge_dir(&src, &dst)?;
            std::fs::remove_dir(&src)?;
        } else {
            sideline(&dst)?;
            std::fs::rename(&src, &dst).with_context(|| {
                format!("failed to move {} to {}", src.display(), dst.display())
            })?;
        }
    }
    let _ = std::fs::remove_file(old.join(PENDING));
    std::fs::remove_dir(old).with_context(|| format!("failed to remove {}", old.display()))
}

/// Moves `old` to `new`; on a resumed run a `new` the app already filled is merged into instead.
fn move_or_merge(old: &Path, new: &Path, resume: bool) -> Result<bool> {
    if resume && old.is_dir() && !is_free(new) {
        merge_dir(old, new)?;
        return Ok(true);
    }
    move_dir(old, new)
}

/// Moves the old identifier's folders to `new_config` and `new_data` when the new ones do not
/// hold anything yet, and fixes the paths inside. Nothing happens on a fresh install or after a
/// finished run (the old folders are gone and no marker is left). A run that failed partway keeps
/// its marker and is resumed on the next start. Call it before anything creates the new folders.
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
    let resume = pairs
        .iter()
        .any(|(old, new)| old.join(PENDING).is_file() || new.join(PENDING).is_file());
    if !resume {
        let Some((first, _)) = pairs.iter().find(|(old, new)| old.is_dir() && is_free(new)) else {
            return Ok(report);
        };
        std::fs::write(first.join(PENDING), b"")
            .with_context(|| format!("failed to mark {}", first.display()))?;
    }
    if resume {
        // The old copy of the marker is deleted by `merge_dir`; the new config folder is never
        // removed by a run, so the marker kept there survives a failure anywhere below.
        std::fs::create_dir_all(new_config)
            .with_context(|| format!("failed to create {}", new_config.display()))?;
        std::fs::write(new_config.join(PENDING), b"")
            .with_context(|| format!("failed to mark {}", new_config.display()))?;
    }
    for (old, new) in &pairs {
        if move_or_merge(old, new, resume)? {
            report.moved.push((old.clone(), new.clone()));
        }
    }
    report.ca_path_rewritten =
        rewrite_ca_path(&new_config.join("config.json"), &old_config, new_config)?;
    let queue_file = new_data.join("queue.sqlite");
    if queue_file.is_file() {
        report.queue_rows_rewritten =
            Queue::open(&queue_file)?.rebase_paths(&old_data, new_data)?;
    }
    // Last: only now is the run finished.
    for (old, new) in &pairs {
        for dir in [old, new] {
            let _ = std::fs::remove_file(dir.join(PENDING));
        }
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

    fn fresh_state(config: &Path, data: &Path) {
        std::fs::create_dir_all(config).unwrap();
        std::fs::write(config.join("config.json"), "{}").unwrap();
        std::fs::create_dir_all(data.join("logs")).unwrap();
        std::fs::write(data.join("logs").join("x.log"), "log").unwrap();
        Queue::open(&data.join("queue.sqlite")).unwrap();
    }

    #[test]
    fn resumes_when_only_the_config_moved_and_the_app_filled_the_data_folder() {
        let root = scratch("resume-data");
        let (old_c, old_d) = (
            root.join(".config").join(OLD_IDENTIFIER),
            root.join("share").join(OLD_IDENTIFIER),
        );
        let (new_c, new_d) = (
            root.join(".config").join("io.github.holetz.eclume"),
            root.join("share").join("io.github.holetz.eclume"),
        );
        seed(&old_c, &old_d);
        std::fs::write(old_c.join(PENDING), b"").unwrap();
        std::fs::rename(&old_c, &new_c).unwrap();
        fresh_state(&root.join("unused"), &new_d);
        let report = migrate(&new_c, &new_d).unwrap();
        assert_migrated(&new_c, &new_d, &report);
        assert!(!old_d.exists());
        assert!(new_d.join("logs").join("x.log").is_file());
        assert!(new_d.join("queue.sqlite.pre-migration").is_file());
        assert!(!new_c.join(PENDING).exists() && !new_d.join(PENDING).exists());
        assert_eq!(migrate(&new_c, &new_d).unwrap(), Report::default());
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn resumes_when_nothing_moved_and_the_app_filled_both_new_folders() {
        let root = scratch("resume-all");
        let (old_c, old_d) = (
            root.join(".config").join(OLD_IDENTIFIER),
            root.join("share").join(OLD_IDENTIFIER),
        );
        let (new_c, new_d) = (
            root.join(".config").join("io.github.holetz.eclume"),
            root.join("share").join("io.github.holetz.eclume"),
        );
        seed(&old_c, &old_d);
        std::fs::write(old_c.join(PENDING), b"").unwrap();
        fresh_state(&new_c, &new_d);
        let report = migrate(&new_c, &new_d).unwrap();
        assert_eq!(report.moved.len(), 2);
        assert_migrated(&new_c, &new_d, &report);
        assert!(!old_c.exists() && !old_d.exists());
        assert!(new_c.join("config.json.pre-migration").is_file());
        assert!(!new_c.join(PENDING).exists());
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn a_failed_queue_fix_is_retried_on_the_next_start() {
        let root = scratch("retry");
        let (old_c, old_d) = (
            root.join(".config").join(OLD_IDENTIFIER),
            root.join("share").join(OLD_IDENTIFIER),
        );
        let (new_c, new_d) = (
            root.join(".config").join("io.github.holetz.eclume"),
            root.join("share").join("io.github.holetz.eclume"),
        );
        seed(&old_c, &old_d);
        let good = std::fs::read(old_d.join("queue.sqlite")).unwrap();
        std::fs::write(old_d.join("queue.sqlite"), "not a database").unwrap();
        for entry in std::fs::read_dir(&old_d).unwrap() {
            let path = entry.unwrap().path();
            if path.to_string_lossy().contains("queue.sqlite-") {
                std::fs::remove_file(path).unwrap();
            }
        }
        // First start: both folders move, then the queue cannot be opened.
        assert!(migrate(&new_c, &new_d).is_err());
        assert!(new_c.join(PENDING).is_file());
        // The cause goes away (the queue is readable again); the next start finishes the run.
        std::fs::write(new_d.join("queue.sqlite"), good).unwrap();
        let report = migrate(&new_c, &new_d).unwrap();
        assert!(report.moved.is_empty());
        assert!(!report.ca_path_rewritten);
        assert_eq!(report.queue_rows_rewritten, 1);
        let rec = Queue::open(&new_d.join("queue.sqlite"))
            .unwrap()
            .get("a")
            .unwrap()
            .unwrap();
        assert_eq!(rec.path, new_d.join("gravacoes").join("a.ogg"));
        assert!(!new_c.join(PENDING).exists());
        assert_eq!(migrate(&new_c, &new_d).unwrap(), Report::default());
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn a_second_failure_after_a_resume_is_resumed_again() {
        let root = scratch("second-failure");
        let (old_c, old_d) = (
            root.join(".config").join(OLD_IDENTIFIER),
            root.join("share").join(OLD_IDENTIFIER),
        );
        let (new_c, new_d) = (
            root.join(".config").join("io.github.holetz.eclume"),
            root.join("share").join("io.github.holetz.eclume"),
        );
        seed(&old_c, &old_d);
        let good = std::fs::read(old_d.join("queue.sqlite")).unwrap();
        for entry in std::fs::read_dir(&old_d).unwrap() {
            let path = entry.unwrap().path();
            if path.to_string_lossy().contains("queue.sqlite-") {
                std::fs::remove_file(path).unwrap();
            }
        }
        // Start 1 failed after writing the marker: the app then filled both new folders.
        std::fs::write(old_c.join(PENDING), b"").unwrap();
        fresh_state(&new_c, &new_d);
        // Start 2 resumes, merges both folders (the old ones are gone) and the queue cannot open.
        std::fs::write(old_d.join("queue.sqlite"), "not a database").unwrap();
        assert!(migrate(&new_c, &new_d).is_err());
        assert!(!old_c.exists() && !old_d.exists());
        assert!(new_c.join(PENDING).is_file());
        // Start 3: the cause goes away and the run must finish.
        std::fs::write(new_d.join("queue.sqlite"), good).unwrap();
        let report = migrate(&new_c, &new_d).unwrap();
        assert_eq!(report.queue_rows_rewritten, 1);
        assert!(!new_c.join(PENDING).exists() && !new_d.join(PENDING).exists());
        let rec = Queue::open(&new_d.join("queue.sqlite"))
            .unwrap()
            .get("a")
            .unwrap()
            .unwrap();
        assert_eq!(rec.path, new_d.join("gravacoes").join("a.ogg"));
        assert_eq!(migrate(&new_c, &new_d).unwrap(), Report::default());
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn two_resumes_with_fresh_queues_in_between_keep_every_earlier_queue() {
        let root = scratch("keep-set-aside");
        let (old_c, old_d) = (
            root.join(".config").join(OLD_IDENTIFIER),
            root.join("share").join(OLD_IDENTIFIER),
        );
        let (new_c, new_d) = (
            root.join(".config").join("io.github.holetz.eclume"),
            root.join("share").join("io.github.holetz.eclume"),
        );
        let record = |dir: &Path, id: &str| {
            let q = Queue::open(&dir.join("queue.sqlite")).unwrap();
            q.begin(id, &dir.join("gravacoes").join(format!("{id}.ogg")), 1)
                .unwrap();
        };
        let has = |file: &Path, id: &str| Queue::open(file).unwrap().get(id).unwrap().is_some();
        seed(&old_c, &old_d);
        std::fs::write(old_c.join(PENDING), b"").unwrap();
        // Start 1 failed: the app recorded r1 in a fresh queue of the new data folder.
        fresh_state(&new_c, &new_d);
        std::fs::remove_file(new_d.join("queue.sqlite")).unwrap();
        record(&new_d, "r1");
        // Start 2 resumes and fails (a corrupt old queue cannot be rewritten); the app records r2.
        std::fs::write(old_d.join("queue.sqlite"), "not a database").unwrap();
        assert!(migrate(&new_c, &new_d).is_err());
        assert!(has(&new_d.join("queue.sqlite.pre-migration"), "r1"));
        std::fs::remove_file(new_d.join("queue.sqlite")).unwrap();
        record(&new_d, "r2");
        // An old entry that failed to move is still in the old folder at start 3.
        std::fs::create_dir_all(&old_d).unwrap();
        Queue::open(&old_d.join("queue.sqlite")).unwrap();
        // Start 3 resumes again: both earlier queues must survive next to each other.
        let _ = migrate(&new_c, &new_d);
        assert!(has(&new_d.join("queue.sqlite.pre-migration"), "r1"));
        assert!(has(&new_d.join("queue.sqlite.pre-migration.1"), "r2"));
        std::fs::remove_dir_all(root).unwrap();
    }
}
