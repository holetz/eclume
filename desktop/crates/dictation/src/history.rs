//! The last dictations, kept only on this computer, in the app data directory.

use std::fs;
use std::path::{Path, PathBuf};

use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};

/// The default number of dictations kept.
pub const DEFAULT_SIZE: usize = 20;
/// The most a person can ask to keep.
pub const MAX_SIZE: usize = 100;

/// One dictation.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Entry {
    /// Unique and increasing: the time it was added, in milliseconds.
    pub id: u64,
    pub raw: String,
    #[serde(default)]
    pub rewritten: Option<String>,
    #[serde(default)]
    pub template_id: Option<String>,
    #[serde(default)]
    pub template_name: Option<String>,
}

/// The history file: newest first, trimmed to `size`.
pub struct History {
    path: PathBuf,
    size: usize,
    entries: Vec<Entry>,
}

impl History {
    /// Opens `<dir>/dictations.json`; a missing or unreadable file is an empty history.
    pub fn open(dir: &Path, size: usize) -> Self {
        let path = dir.join("dictations.json");
        let entries = fs::read(&path)
            .ok()
            .and_then(|bytes| serde_json::from_slice(&bytes).ok())
            .unwrap_or_default();
        let mut history = Self {
            path,
            size: size.clamp(1, MAX_SIZE),
            entries,
        };
        history.entries.truncate(history.size);
        history
    }

    pub fn entries(&self) -> &[Entry] {
        &self.entries
    }

    pub fn get(&self, id: u64) -> Option<&Entry> {
        self.entries.iter().find(|entry| entry.id == id)
    }

    /// Adds a dictation at the top and returns its id.
    pub fn push(&mut self, now_ms: u64, raw: &str, template: Option<(&str, &str)>) -> Result<u64> {
        self.push_evicting(now_ms, raw, template).map(|(id, _)| id)
    }

    /// Like [`push`](History::push), and also returns the entries a full history dropped to make
    /// room (oldest last), so [`undo_push`](History::undo_push) can put them back.
    pub fn push_evicting(
        &mut self,
        now_ms: u64,
        raw: &str,
        template: Option<(&str, &str)>,
    ) -> Result<(u64, Vec<Entry>)> {
        let id = self
            .entries
            .first()
            .map_or(now_ms, |newest| now_ms.max(newest.id + 1));
        self.entries.insert(
            0,
            Entry {
                id,
                raw: raw.to_string(),
                rewritten: None,
                template_id: template.map(|(id, _)| id.to_string()),
                template_name: template.map(|(_, name)| name.to_string()),
            },
        );
        let evicted = self.entries.split_off(self.size.min(self.entries.len()));
        self.save()?;
        Ok((id, evicted))
    }

    /// Takes back a [`push_evicting`](History::push_evicting): drops the entry `id` and puts the
    /// `evicted` ones back at the end, in one save, so the history is as it was before the push.
    pub fn undo_push(&mut self, id: u64, evicted: Vec<Entry>) -> Result<()> {
        self.entries.retain(|entry| entry.id != id);
        self.entries.extend(evicted);
        self.entries.truncate(self.size);
        self.save()
    }

    /// Records a template result (or an edit) on an entry.
    pub fn set_result(
        &mut self,
        id: u64,
        rewritten: Option<&str>,
        template: Option<(&str, &str)>,
    ) -> Result<()> {
        if let Some(entry) = self.entries.iter_mut().find(|entry| entry.id == id) {
            entry.rewritten = rewritten.map(str::to_string);
            if let Some((template_id, name)) = template {
                entry.template_id = Some(template_id.to_string());
                entry.template_name = Some(name.to_string());
            }
        }
        self.save()
    }

    /// Drops one dictation (a cancelled one leaves none behind); an unknown id changes nothing.
    pub fn remove(&mut self, id: u64) -> Result<()> {
        let before = self.entries.len();
        self.entries.retain(|entry| entry.id != id);
        if self.entries.len() == before {
            return Ok(());
        }
        self.save()
    }

    /// Changes how many dictations are kept.
    pub fn resize(&mut self, size: usize) -> Result<()> {
        self.size = size.clamp(1, MAX_SIZE);
        self.entries.truncate(self.size);
        self.save()
    }

    /// Erases every dictation, the file included.
    pub fn clear(&mut self) -> Result<()> {
        self.entries.clear();
        match fs::remove_file(&self.path) {
            Err(err) if err.kind() != std::io::ErrorKind::NotFound => {
                Err(err).context("falha ao limpar o histórico de ditados")
            }
            _ => Ok(()),
        }
    }

    fn save(&self) -> Result<()> {
        if let Some(dir) = self.path.parent() {
            fs::create_dir_all(dir)?;
        }
        let partial = self.path.with_extension("json.part");
        fs::write(&partial, serde_json::to_vec(&self.entries)?)?;
        fs::rename(&partial, &self.path).context("falha ao salvar o histórico de ditados")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn dir(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("eclume-hist-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        dir
    }

    #[test]
    fn newest_first_trimmed_and_persisted() {
        let dir = dir("trim");
        let mut history = History::open(&dir, 2);
        history.push(1, "um", None).unwrap();
        history.push(2, "dois", Some(("t1", "E-mail"))).unwrap();
        history.push(3, "três", None).unwrap();
        let raws: Vec<_> = history.entries().iter().map(|e| e.raw.as_str()).collect();
        assert_eq!(raws, ["três", "dois"]);
        let reopened = History::open(&dir, 2);
        assert_eq!(reopened.entries(), history.entries());
        assert_eq!(
            reopened.entries()[1].template_name.as_deref(),
            Some("E-mail")
        );
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn remove_drops_one_entry_and_persists() {
        let dir = dir("remove");
        let mut history = History::open(&dir, 5);
        history.push(1, "um", None).unwrap();
        let second = history.push(2, "dois", None).unwrap();
        history.remove(second).unwrap();
        history.remove(999).unwrap();
        let raws: Vec<_> = history.entries().iter().map(|e| e.raw.as_str()).collect();
        assert_eq!(raws, ["um"]);
        assert_eq!(History::open(&dir, 5).entries(), history.entries());
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn undoing_a_push_into_a_full_history_brings_the_evicted_entry_back() {
        let dir = dir("undo");
        let mut history = History::open(&dir, 2);
        history.push(1, "um", None).unwrap();
        history.push(2, "dois", None).unwrap();
        let before = history.entries().to_vec();
        let (id, evicted) = history.push_evicting(3, "três", None).unwrap();
        assert_eq!(evicted.len(), 1);
        assert_eq!(evicted[0].raw, "um");
        history.undo_push(id, evicted).unwrap();
        assert_eq!(history.entries(), before);
        assert_eq!(History::open(&dir, 2).entries(), before);
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn a_push_into_a_history_with_room_evicts_nothing() {
        let dir = dir("noevict");
        let mut history = History::open(&dir, 3);
        history.push(1, "um", None).unwrap();
        let (id, evicted) = history.push_evicting(2, "dois", None).unwrap();
        assert!(evicted.is_empty());
        history.undo_push(id, evicted).unwrap();
        let raws: Vec<_> = history.entries().iter().map(|e| e.raw.as_str()).collect();
        assert_eq!(raws, ["um"]);
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn ids_stay_unique_within_the_same_millisecond() {
        let dir = dir("ids");
        let mut history = History::open(&dir, 5);
        let a = history.push(10, "a", None).unwrap();
        let b = history.push(10, "b", None).unwrap();
        assert!(b > a);
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn result_resize_and_clear() {
        let dir = dir("edit");
        let mut history = History::open(&dir, 5);
        let id = history.push(1, "oi", None).unwrap();
        history
            .set_result(id, Some("Olá"), Some(("t2", "Prompt")))
            .unwrap();
        let entry = history.get(id).unwrap();
        assert_eq!(entry.rewritten.as_deref(), Some("Olá"));
        assert_eq!(entry.template_id.as_deref(), Some("t2"));
        history.push(2, "dois", None).unwrap();
        history.resize(1).unwrap();
        assert_eq!(history.entries().len(), 1);
        history.clear().unwrap();
        assert!(history.entries().is_empty());
        assert!(History::open(&dir, 5).entries().is_empty());
        history.clear().unwrap();
        fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn a_corrupt_file_is_an_empty_history() {
        let dir = dir("corrupt");
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("dictations.json"), b"{not json").unwrap();
        assert!(History::open(&dir, 5).entries().is_empty());
        fs::remove_dir_all(&dir).unwrap();
    }
}
