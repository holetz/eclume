//! From a clip to the focused app: transcribe, put the raw text on the clipboard first (a slow
//! rewrite never loses the dictation), rewrite when a template was asked for, replace the
//! clipboard with the result and paste. After a paste that was sent, the clipboard text from before
//! the dictation can be put back, so the dictation is pasted without staying on the clipboard. The
//! network and the system are traits so the order is tested without either. A cancel ends the
//! dictation as [`Cancelled`] at whichever step it lands, never as a delivery.

use anyhow::Result;

use crate::history::History;
use crate::paste::PasteKey;

/// A dictation the person cancelled while it was being written. The session's guards return it,
/// [`run`] passes it on, and the session discards the result without a notice and keeps the clip.
#[derive(Debug)]
pub struct Cancelled;

impl std::fmt::Display for Cancelled {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("the dictation was cancelled")
    }
}

impl std::error::Error for Cancelled {}

/// What the server does with the clip and the text.
pub trait Transcriber {
    /// The clip's text (empty when there was no speech).
    fn transcribe(&self, wav: Vec<u8>) -> Result<String>;
    /// The text rewritten by the template.
    fn rewrite(&self, template_id: &str, text: &str) -> Result<String>;
}

/// What the system does with the text.
pub trait Delivery {
    /// Puts the text on the clipboard (and the primary selection where there is one).
    fn set_text(&self, text: &str) -> Result<()>;
    /// Sends the paste key to the focused app; `false` when it could not be injected.
    fn paste(&self, key: PasteKey) -> bool;
    /// The text on the clipboard now; `None` when it holds no text or cannot be read.
    fn get_text(&self) -> Option<String>;
    /// Puts `previous` back on the clipboard once the focused app had time to read `delivered`,
    /// unless the clipboard no longer holds `delivered` by then.
    fn restore(&self, previous: &str, delivered: &str);
    /// Puts the clipboard back at once after a cancelled dictation, unless it no longer holds
    /// `copied`: `previous`, or empty when it held no text before (`None`). No paste is waiting to
    /// be read, so unlike [`restore`] it does not wait: a quick "Desfazer" must not read the
    /// cancelled text as the clipboard from before. Defaults to [`restore`] for a text before and
    /// to nothing without one.
    ///
    /// [`restore`]: Delivery::restore
    fn restore_cancelled(&self, previous: Option<&str>, copied: &str) {
        if let Some(previous) = previous {
            self.restore(previous, copied);
        }
    }
    /// The primary selection text now (Linux middle-click); `None` where there is none, it holds no
    /// text or it cannot be read.
    fn primary_text(&self) -> Option<String> {
        None
    }
    /// Puts the primary selection back at once after a cancelled dictation, unless it no longer
    /// holds `copied`: `previous`, or empty when it held no text before (`None`). Nothing where
    /// there is no primary selection.
    fn restore_primary_cancelled(&self, _previous: Option<&str>, _copied: &str) {}
    /// Whether the person cancelled the dictation: a paste key not sent then ends it as
    /// [`Cancelled`] rather than as text waiting on the clipboard.
    fn cancelled(&self) -> bool {
        false
    }
}

/// A template picked by a shortcut slot.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Template {
    pub id: String,
    pub name: String,
}

/// Where a dictation is, reported as it moves so a window can say what is happening. It carries
/// the template's name, never any text of the dictation.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Stage {
    Transcribing,
    /// Rewriting with the template of this name.
    Rewriting(String),
    Pasting,
}

/// How a dictation ended.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Outcome {
    /// The clip held no speech.
    NoSpeech,
    Delivered(Delivered),
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Delivered {
    /// The history entry.
    pub entry: u64,
    pub raw: String,
    pub rewritten: Option<String>,
    /// The text that ended on the clipboard: the rewrite, or the raw text.
    pub text: String,
    /// The paste key was injected (`false`: the text only waits on the clipboard).
    pub pasted: bool,
    /// The clipboard text from before the dictation is being put back.
    pub restored: bool,
    /// The rewrite failed and the raw text was delivered instead.
    pub rewrite_failed: bool,
}

/// Runs one dictation. `restore` puts the clipboard text from before back after a sent paste;
/// `progress` hears each stage as it starts.
#[allow(clippy::too_many_arguments)]
pub fn run(
    wav: Vec<u8>,
    template: Option<&Template>,
    paste: PasteKey,
    restore: bool,
    transcriber: &dyn Transcriber,
    delivery: &dyn Delivery,
    history: &mut History,
    now_ms: u64,
    progress: &mut dyn FnMut(Stage),
) -> Result<Outcome> {
    progress(Stage::Transcribing);
    let raw = transcriber.transcribe(wav)?.trim().to_string();
    if raw.is_empty() {
        return Ok(Outcome::NoSpeech);
    }
    let (entry, evicted) = history.push_evicting(
        now_ms,
        &raw,
        template.map(|template| (template.id.as_str(), template.name.as_str())),
    )?;
    // Read before the first write: afterwards the clipboard holds the dictation. A cancel needs it
    // too, to put it back.
    let before = delivery.get_text();
    let before_primary = delivery.primary_text();
    let previous = if restore && paste.injects() {
        before.clone()
    } else {
        None
    };
    // The last text this dictation put on the clipboard.
    let mut copied: Option<String> = None;
    let mut deliver = || -> Result<Outcome> {
        delivery.set_text(&raw)?;
        copied = Some(raw.clone());
        let mut rewritten = None;
        let mut rewrite_failed = false;
        if let Some(template) = template {
            progress(Stage::Rewriting(template.name.clone()));
            match transcriber.rewrite(&template.id, &raw) {
                Ok(text) if !text.trim().is_empty() => rewritten = Some(text.trim().to_string()),
                Ok(_) => rewrite_failed = true,
                // A cancel is not a failed rewrite: nothing more is copied or pasted.
                Err(err) if err.is::<Cancelled>() => return Err(err),
                Err(err) => {
                    log::warn!("dictation rewrite failed: {err:#}");
                    rewrite_failed = true;
                }
            }
        }
        if let (Some(text), Some(template)) = (&rewritten, template) {
            delivery.set_text(text)?;
            copied = Some(text.clone());
            history.set_result(
                entry,
                Some(text),
                Some((template.id.as_str(), template.name.as_str())),
            )?;
        }
        let text = rewritten.clone().unwrap_or_else(|| raw.clone());
        if paste.injects() {
            progress(Stage::Pasting);
        }
        let pasted = paste.injects() && delivery.paste(paste);
        if !pasted && delivery.cancelled() {
            // The cancel held the paste back, or landed after the text was copied.
            return Err(Cancelled.into());
        }
        let restored = match previous.as_deref() {
            Some(previous) if pasted && previous != text => {
                delivery.restore(previous, &text);
                true
            }
            _ => false,
        };
        Ok(Outcome::Delivered(Delivered {
            entry,
            raw: raw.clone(),
            rewritten,
            text,
            pasted,
            restored,
            rewrite_failed,
        }))
    };
    let result = deliver();
    if result.as_ref().is_err_and(|err| err.is::<Cancelled>()) {
        // A cancelled dictation leaves what a cancel while transcribing leaves: the history as it
        // was (the entry it added gone, what a full history dropped for it back), and CLIPBOARD and
        // PRIMARY as they were: the text from before back, or, with no text before, the copied
        // text cleared.
        let _ = history.undo_push(entry, evicted);
        if let Some(copied) = copied {
            if before.as_deref() != Some(copied.as_str()) {
                delivery.restore_cancelled(before.as_deref(), &copied);
            }
            if before_primary.as_deref() != Some(copied.as_str()) {
                delivery.restore_primary_cancelled(before_primary.as_deref(), &copied);
            }
        }
    }
    result
}

#[cfg(test)]
mod tests {
    use std::cell::RefCell;

    use super::*;

    #[derive(Default)]
    struct Fake {
        text: String,
        rewrite: Option<Result<String, String>>,
        log: RefCell<Vec<String>>,
        can_paste: bool,
        clipboard: Option<String>,
        /// The rewrite ends as the session's guard ends it after a cancel.
        rewrite_cancelled: bool,
        /// What `Delivery::cancelled` answers.
        cancelled: bool,
        /// What the primary selection holds before the dictation.
        primary: Option<String>,
        /// The primary restores, as `previous over copied`.
        primary_log: RefCell<Vec<String>>,
    }

    impl Transcriber for Fake {
        fn transcribe(&self, _wav: Vec<u8>) -> Result<String> {
            self.log.borrow_mut().push("transcribe".into());
            Ok(self.text.clone())
        }

        fn rewrite(&self, template_id: &str, text: &str) -> Result<String> {
            self.log
                .borrow_mut()
                .push(format!("rewrite {template_id} {text}"));
            if self.rewrite_cancelled {
                return Err(Cancelled.into());
            }
            match self.rewrite.clone().unwrap() {
                Ok(text) => Ok(text),
                Err(err) => Err(anyhow::anyhow!(err)),
            }
        }
    }

    impl Delivery for Fake {
        fn set_text(&self, text: &str) -> Result<()> {
            self.log.borrow_mut().push(format!("set {text}"));
            Ok(())
        }

        fn paste(&self, key: PasteKey) -> bool {
            self.log.borrow_mut().push(format!("paste {}", key.id()));
            self.can_paste
        }

        fn get_text(&self) -> Option<String> {
            self.log.borrow_mut().push("get".into());
            self.clipboard.clone()
        }

        fn restore(&self, previous: &str, delivered: &str) {
            self.log
                .borrow_mut()
                .push(format!("restore {previous} over {delivered}"));
        }

        fn restore_cancelled(&self, previous: Option<&str>, copied: &str) {
            let line = match previous {
                Some(previous) => format!("restore-cancelled {previous} over {copied}"),
                None => format!("clear-cancelled {copied}"),
            };
            self.log.borrow_mut().push(line);
        }

        fn primary_text(&self) -> Option<String> {
            self.primary.clone()
        }

        fn restore_primary_cancelled(&self, previous: Option<&str>, copied: &str) {
            let line = match previous {
                Some(previous) => format!("{previous} over {copied}"),
                None => format!("clear {copied}"),
            };
            self.primary_log.borrow_mut().push(line);
        }

        fn cancelled(&self) -> bool {
            self.cancelled
        }
    }

    fn history(name: &str) -> (History, std::path::PathBuf) {
        let dir = std::env::temp_dir().join(format!("eclume-flow-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        (History::open(&dir, 20), dir)
    }

    fn template() -> Template {
        Template {
            id: "t1".into(),
            name: "E-mail".into(),
        }
    }

    #[test]
    fn raw_dictation_is_copied_then_pasted() {
        let (mut history, dir) = history("raw");
        let fake = Fake {
            text: " oi time ".into(),
            can_paste: true,
            ..Fake::default()
        };
        let outcome = run(
            vec![],
            None,
            PasteKey::ShiftInsert,
            false,
            &fake,
            &fake,
            &mut history,
            1,
            &mut |_| {},
        )
        .unwrap();
        let Outcome::Delivered(done) = outcome else {
            panic!("expected a delivery")
        };
        assert_eq!(done.text, "oi time");
        assert!(done.pasted && !done.rewrite_failed);
        assert_eq!(
            *fake.log.borrow(),
            ["transcribe", "get", "set oi time", "paste shift-insert"]
        );
        assert_eq!(history.entries()[0].raw, "oi time");
        std::fs::remove_dir_all(dir).ok();
    }

    #[test]
    fn the_raw_text_is_on_the_clipboard_before_the_rewrite_and_the_result_replaces_it() {
        let (mut history, dir) = history("template");
        let fake = Fake {
            text: "manda pro time".into(),
            rewrite: Some(Ok("Prezados,".into())),
            can_paste: true,
            ..Fake::default()
        };
        let template = template();
        let outcome = run(
            vec![],
            Some(&template),
            PasteKey::CtrlV,
            false,
            &fake,
            &fake,
            &mut history,
            1,
            &mut |_| {},
        )
        .unwrap();
        let Outcome::Delivered(done) = outcome else {
            panic!()
        };
        assert_eq!(done.rewritten.as_deref(), Some("Prezados,"));
        assert_eq!(
            *fake.log.borrow(),
            [
                "transcribe",
                "get",
                "set manda pro time",
                "rewrite t1 manda pro time",
                "set Prezados,",
                "paste ctrl-v"
            ]
        );
        let entry = &history.entries()[0];
        assert_eq!(entry.rewritten.as_deref(), Some("Prezados,"));
        assert_eq!(entry.template_name.as_deref(), Some("E-mail"));
        std::fs::remove_dir_all(dir).ok();
    }

    #[test]
    fn a_failed_rewrite_pastes_the_raw_text_and_says_so() {
        let (mut history, dir) = history("fail");
        let fake = Fake {
            text: "oi".into(),
            rewrite: Some(Err("rewrite_unavailable".into())),
            can_paste: true,
            ..Fake::default()
        };
        let template = template();
        let Outcome::Delivered(done) = run(
            vec![],
            Some(&template),
            PasteKey::ShiftInsert,
            false,
            &fake,
            &fake,
            &mut history,
            1,
            &mut |_| {},
        )
        .unwrap() else {
            panic!()
        };
        assert!(done.rewrite_failed && done.pasted);
        assert_eq!(done.text, "oi");
        assert_eq!(done.rewritten, None);
        std::fs::remove_dir_all(dir).ok();
    }

    #[test]
    fn a_cancelled_rewrite_ends_the_dictation_as_cancelled_and_pastes_nothing() {
        let (mut history, dir) = history("cancelrewrite");
        let fake = Fake {
            text: "oi".into(),
            rewrite_cancelled: true,
            can_paste: true,
            ..Fake::default()
        };
        let template = template();
        let outcome = run(
            vec![],
            Some(&template),
            PasteKey::CtrlV,
            false,
            &fake,
            &fake,
            &mut history,
            1,
            &mut |_| {},
        );
        let err = outcome.expect_err("a cancel is not a failed rewrite");
        assert!(err.is::<Cancelled>(), "{err:#}");
        assert_eq!(
            *fake.log.borrow(),
            [
                "transcribe",
                "get",
                "set oi",
                "rewrite t1 oi",
                "clear-cancelled oi"
            ],
            "nothing is pasted after the cancel, and the cancelled text is cleared"
        );
        std::fs::remove_dir_all(dir).ok();
    }

    #[test]
    fn a_paste_key_not_sent_because_of_a_cancel_ends_the_dictation_as_cancelled() {
        for key in [PasteKey::ShiftInsert, PasteKey::None] {
            let (mut history, dir) = history("cancelpaste");
            let fake = Fake {
                text: "oi".into(),
                cancelled: true,
                ..Fake::default()
            };
            let outcome = run(
                vec![],
                None,
                key,
                false,
                &fake,
                &fake,
                &mut history,
                1,
                &mut |_| {},
            );
            let err = outcome.expect_err("a cancel is not text waiting on the clipboard");
            assert!(err.is::<Cancelled>(), "{key:?}: {err:#}");
            std::fs::remove_dir_all(dir).ok();
        }

        // A paste key already sent stays a delivery: the text is in the app.
        let sent = Fake {
            text: "oi".into(),
            can_paste: true,
            cancelled: true,
            ..Fake::default()
        };
        let done = restoring("cancelsent", &sent, PasteKey::ShiftInsert, false);
        assert!(done.pasted);
    }

    /// Runs a dictation to its end and returns the outcome, the history's entry count and the log.
    fn ended(
        name: &str,
        fake: &Fake,
        template: Option<&Template>,
        key: PasteKey,
    ) -> (Result<Outcome>, usize) {
        let (mut history, dir) = history(name);
        let outcome = run(
            vec![],
            template,
            key,
            false,
            fake,
            fake,
            &mut history,
            1,
            &mut |_| {},
        );
        let entries = history.entries().len();
        std::fs::remove_dir_all(dir).ok();
        (outcome, entries)
    }

    #[test]
    fn a_cancel_while_rewriting_leaves_no_history_entry_and_the_clipboard_as_it_was() {
        let fake = Fake {
            text: "oi".into(),
            rewrite_cancelled: true,
            can_paste: true,
            clipboard: Some("antes".into()),
            ..Fake::default()
        };
        let (outcome, entries) = ended("leave-rewrite", &fake, Some(&template()), PasteKey::CtrlV);
        assert!(outcome.is_err_and(|err| err.is::<Cancelled>()));
        assert_eq!(entries, 0, "the cancelled dictation is not in the history");
        assert_eq!(
            *fake.log.borrow(),
            [
                "transcribe",
                "get",
                "set oi",
                "rewrite t1 oi",
                "restore-cancelled antes over oi"
            ],
            "the clipboard text from before is put back over the raw text"
        );
    }

    #[test]
    fn a_cancel_puts_the_primary_selection_back_too() {
        let fake = Fake {
            text: "oi".into(),
            rewrite_cancelled: true,
            clipboard: Some("antes".into()),
            primary: Some("selecionado".into()),
            ..Fake::default()
        };
        let (outcome, _) = ended("primary", &fake, Some(&template()), PasteKey::CtrlV);
        assert!(outcome.is_err_and(|err| err.is::<Cancelled>()));
        assert_eq!(*fake.primary_log.borrow(), ["selecionado over oi"]);

        // No primary text before: the copied text is cleared from it. A delivered dictation
        // restores none.
        let none = Fake {
            text: "oi".into(),
            cancelled: true,
            clipboard: Some("antes".into()),
            ..Fake::default()
        };
        let _ = ended("primary-none", &none, None, PasteKey::CtrlV);
        assert_eq!(*none.primary_log.borrow(), ["clear oi"]);
        let sent = Fake {
            text: "oi".into(),
            can_paste: true,
            primary: Some("selecionado".into()),
            ..Fake::default()
        };
        let _ = ended("primary-sent", &sent, None, PasteKey::CtrlV);
        assert!(sent.primary_log.borrow().is_empty());
    }

    #[test]
    fn a_cancel_leaves_a_full_history_exactly_as_it_was() {
        let dir = std::env::temp_dir().join(format!("eclume-flow-full-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let mut history = History::open(&dir, 2);
        history.push(1, "um", None).unwrap();
        history.push(2, "dois", None).unwrap();
        let before = history.entries().to_vec();
        for (rewrite_cancelled, cancelled) in [(true, false), (false, true)] {
            let fake = Fake {
                text: "três".into(),
                rewrite: Some(Ok("Prezados,".into())),
                rewrite_cancelled,
                cancelled,
                clipboard: Some("antes".into()),
                ..Fake::default()
            };
            let outcome = run(
                vec![],
                Some(&template()),
                PasteKey::CtrlV,
                false,
                &fake,
                &fake,
                &mut history,
                3,
                &mut |_| {},
            );
            assert!(outcome.is_err_and(|err| err.is::<Cancelled>()));
            assert_eq!(history.entries(), before, "every entry is unchanged");
            assert_eq!(History::open(&dir, 2).entries(), before, "and on disk");
        }
        std::fs::remove_dir_all(dir).ok();
    }

    #[test]
    fn a_cancel_before_the_paste_leaves_no_history_entry_and_the_clipboard_as_it_was() {
        // With a rewrite: the rewritten text is what the clipboard holds.
        let rewritten = Fake {
            text: "oi".into(),
            rewrite: Some(Ok("Prezados,".into())),
            cancelled: true,
            clipboard: Some("antes".into()),
            ..Fake::default()
        };
        let (outcome, entries) = ended(
            "leave-paste",
            &rewritten,
            Some(&template()),
            PasteKey::CtrlV,
        );
        assert!(outcome.is_err_and(|err| err.is::<Cancelled>()));
        assert_eq!(entries, 0);
        assert_eq!(
            rewritten.log.borrow().last().map(String::as_str),
            Some("restore-cancelled antes over Prezados,")
        );

        // Without a template, and with no paste key at all.
        for key in [PasteKey::ShiftInsert, PasteKey::None] {
            let raw = Fake {
                text: "oi".into(),
                cancelled: true,
                clipboard: Some("antes".into()),
                ..Fake::default()
            };
            let (outcome, entries) = ended("leave-raw", &raw, None, key);
            assert!(outcome.is_err_and(|err| err.is::<Cancelled>()), "{key:?}");
            assert_eq!(entries, 0, "{key:?}");
            assert_eq!(
                raw.log.borrow().last().map(String::as_str),
                Some("restore-cancelled antes over oi"),
                "{key:?}"
            );
        }
    }

    #[test]
    fn a_cancel_with_no_clipboard_text_before_removes_the_entry_and_clears_the_copied_text() {
        let fake = Fake {
            text: "oi".into(),
            cancelled: true,
            clipboard: None,
            ..Fake::default()
        };
        let (outcome, entries) = ended("leave-empty", &fake, None, PasteKey::ShiftInsert);
        assert!(outcome.is_err_and(|err| err.is::<Cancelled>()));
        assert_eq!(entries, 0);
        assert_eq!(
            fake.log.borrow().last().map(String::as_str),
            Some("clear-cancelled oi"),
            "nothing to put back: the cancelled text is cleared, not left"
        );
        assert!(!fake
            .log
            .borrow()
            .iter()
            .any(|line| line.starts_with("restore")));
        assert_eq!(*fake.primary_log.borrow(), ["clear oi"]);
    }

    #[test]
    fn a_cancel_with_no_text_before_clears_clipboard_and_primary_of_the_last_copied_text() {
        // While rewriting: the raw text is what both hold.
        let rewriting = Fake {
            text: "oi".into(),
            rewrite_cancelled: true,
            ..Fake::default()
        };
        let (outcome, _) = ended(
            "clear-rewrite",
            &rewriting,
            Some(&template()),
            PasteKey::CtrlV,
        );
        assert!(outcome.is_err_and(|err| err.is::<Cancelled>()));
        assert_eq!(
            *rewriting.log.borrow(),
            [
                "transcribe",
                "get",
                "set oi",
                "rewrite t1 oi",
                "clear-cancelled oi"
            ]
        );
        assert_eq!(*rewriting.primary_log.borrow(), ["clear oi"]);

        // Before the paste, with a rewrite: the rewritten text is what both hold.
        let pasting = Fake {
            text: "oi".into(),
            rewrite: Some(Ok("Prezados,".into())),
            cancelled: true,
            ..Fake::default()
        };
        let (outcome, _) = ended("clear-paste", &pasting, Some(&template()), PasteKey::CtrlV);
        assert!(outcome.is_err_and(|err| err.is::<Cancelled>()));
        assert_eq!(
            pasting.log.borrow().last().map(String::as_str),
            Some("clear-cancelled Prezados,")
        );
        assert_eq!(*pasting.primary_log.borrow(), ["clear Prezados,"]);

        // The same text before: each selection already holds it, so nothing is touched.
        let same = Fake {
            text: "oi".into(),
            cancelled: true,
            clipboard: Some("oi".into()),
            primary: Some("oi".into()),
            ..Fake::default()
        };
        let (outcome, _) = ended("clear-same", &same, None, PasteKey::None);
        assert!(outcome.is_err_and(|err| err.is::<Cancelled>()));
        assert_eq!(*same.log.borrow(), ["transcribe", "get", "set oi"]);
        assert!(same.primary_log.borrow().is_empty());
    }

    #[test]
    fn a_delivered_dictation_with_no_text_before_clears_nothing() {
        for (name, key, log) in [
            (
                "kept-pasted",
                PasteKey::CtrlV,
                &["transcribe", "get", "set oi", "paste ctrl-v"][..],
            ),
            (
                "kept-copied",
                PasteKey::None,
                &["transcribe", "get", "set oi"][..],
            ),
        ] {
            let fake = Fake {
                text: "oi".into(),
                can_paste: true,
                ..Fake::default()
            };
            let done = restoring(name, &fake, key, true);
            assert_eq!(done.text, "oi", "{name}");
            assert_eq!(
                *fake.log.borrow(),
                log,
                "{name}: the text stays on the clipboard"
            );
            assert!(fake.primary_log.borrow().is_empty(), "{name}");
        }
    }

    #[test]
    fn a_sent_paste_keeps_its_history_entry_whatever_the_cancel_flag() {
        let fake = Fake {
            text: "oi".into(),
            can_paste: true,
            cancelled: true,
            clipboard: Some("antes".into()),
            ..Fake::default()
        };
        let (outcome, entries) = ended("sent-kept", &fake, None, PasteKey::CtrlV);
        assert!(matches!(outcome, Ok(Outcome::Delivered(done)) if done.pasted));
        assert_eq!(entries, 1);
        assert!(!fake
            .log
            .borrow()
            .iter()
            .any(|line| line.starts_with("restore-cancelled")));
    }

    #[test]
    fn no_speech_delivers_nothing_and_no_paste_key_only_copies() {
        let (mut history, dir) = history("quiet");
        let quiet = Fake {
            text: "  ".into(),
            ..Fake::default()
        };
        assert_eq!(
            run(
                vec![],
                None,
                PasteKey::ShiftInsert,
                false,
                &quiet,
                &quiet,
                &mut history,
                1,
                &mut |_| {}
            )
            .unwrap(),
            Outcome::NoSpeech
        );
        assert_eq!(*quiet.log.borrow(), ["transcribe"]);
        assert!(history.entries().is_empty());

        let copy = Fake {
            text: "oi".into(),
            can_paste: true,
            ..Fake::default()
        };
        let Outcome::Delivered(done) = run(
            vec![],
            None,
            PasteKey::None,
            false,
            &copy,
            &copy,
            &mut history,
            2,
            &mut |_| {},
        )
        .unwrap() else {
            panic!()
        };
        assert!(!done.pasted);
        assert_eq!(*copy.log.borrow(), ["transcribe", "get", "set oi"]);
        std::fs::remove_dir_all(dir).ok();
    }

    #[test]
    fn injection_that_fails_leaves_the_text_on_the_clipboard() {
        let (mut history, dir) = history("noinject");
        let fake = Fake {
            text: "oi".into(),
            can_paste: false,
            ..Fake::default()
        };
        let Outcome::Delivered(done) = run(
            vec![],
            None,
            PasteKey::ShiftInsert,
            false,
            &fake,
            &fake,
            &mut history,
            1,
            &mut |_| {},
        )
        .unwrap() else {
            panic!()
        };
        assert!(!done.pasted);
        assert_eq!(done.text, "oi");
        std::fs::remove_dir_all(dir).ok();
    }

    fn restoring(name: &str, fake: &Fake, key: PasteKey, restore: bool) -> Delivered {
        let (mut history, dir) = history(name);
        let Outcome::Delivered(done) = run(
            vec![],
            None,
            key,
            restore,
            fake,
            fake,
            &mut history,
            1,
            &mut |_| {},
        )
        .unwrap() else {
            panic!("expected a delivery")
        };
        std::fs::remove_dir_all(dir).ok();
        done
    }

    #[test]
    fn a_sent_paste_puts_the_previous_clipboard_text_back() {
        let fake = Fake {
            text: "oi time".into(),
            can_paste: true,
            clipboard: Some("antes".into()),
            ..Fake::default()
        };
        let done = restoring("restore", &fake, PasteKey::CtrlV, true);
        assert!(done.pasted && done.restored);
        assert_eq!(
            *fake.log.borrow(),
            [
                "transcribe",
                "get",
                "set oi time",
                "paste ctrl-v",
                "restore antes over oi time"
            ]
        );
    }

    #[test]
    fn nothing_is_restored_without_a_sent_paste_a_previous_text_or_the_option() {
        let unsent = Fake {
            text: "oi".into(),
            can_paste: false,
            clipboard: Some("antes".into()),
            ..Fake::default()
        };
        let done = restoring("unsent", &unsent, PasteKey::ShiftInsert, true);
        assert!(!done.pasted && !done.restored);
        assert!(!unsent
            .log
            .borrow()
            .iter()
            .any(|line| line.starts_with("restore")));

        let empty = Fake {
            text: "oi".into(),
            can_paste: true,
            clipboard: None,
            ..Fake::default()
        };
        let done = restoring("empty", &empty, PasteKey::ShiftInsert, true);
        assert!(done.pasted && !done.restored);
        assert!(!empty
            .log
            .borrow()
            .iter()
            .any(|line| line.starts_with("restore")));

        let off = Fake {
            text: "oi".into(),
            can_paste: true,
            clipboard: Some("antes".into()),
            ..Fake::default()
        };
        let done = restoring("off", &off, PasteKey::ShiftInsert, false);
        assert!(done.pasted && !done.restored);
        assert_eq!(
            *off.log.borrow(),
            ["transcribe", "get", "set oi", "paste shift-insert"]
        );

        let copy_only = Fake {
            text: "oi".into(),
            can_paste: true,
            clipboard: Some("antes".into()),
            ..Fake::default()
        };
        let done = restoring("copyonly", &copy_only, PasteKey::None, true);
        assert!(!done.pasted && !done.restored);
        assert_eq!(*copy_only.log.borrow(), ["transcribe", "get", "set oi"]);
    }

    fn stages(fake: &Fake, template: Option<&Template>, key: PasteKey) -> Vec<Stage> {
        let (mut history, dir) = history("stages");
        let mut seen = Vec::new();
        run(
            vec![],
            template,
            key,
            false,
            fake,
            fake,
            &mut history,
            1,
            &mut |stage| seen.push(stage),
        )
        .unwrap();
        std::fs::remove_dir_all(dir).ok();
        seen
    }

    #[test]
    fn stages_come_in_order_and_rewriting_needs_a_template() {
        let plain = Fake {
            text: "oi".into(),
            can_paste: true,
            ..Fake::default()
        };
        assert_eq!(
            stages(&plain, None, PasteKey::CtrlV),
            [Stage::Transcribing, Stage::Pasting]
        );

        let with_template = Fake {
            text: "oi".into(),
            rewrite: Some(Ok("Prezados,".into())),
            can_paste: true,
            ..Fake::default()
        };
        assert_eq!(
            stages(&with_template, Some(&template()), PasteKey::CtrlV),
            [
                Stage::Transcribing,
                Stage::Rewriting("E-mail".into()),
                Stage::Pasting
            ]
        );
        assert_eq!(
            stages(&plain, None, PasteKey::None),
            [Stage::Transcribing],
            "no paste key, no pasting stage"
        );
    }

    #[test]
    fn no_speech_stops_after_transcribing() {
        let quiet = Fake {
            text: " ".into(),
            ..Fake::default()
        };
        assert_eq!(
            stages(&quiet, Some(&template()), PasteKey::CtrlV),
            [Stage::Transcribing]
        );
    }
}
