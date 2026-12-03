//! From a clip to the focused app: transcribe, put the raw text on the clipboard first (a slow
//! rewrite never loses the dictation), rewrite when a template was asked for, replace the
//! clipboard with the result and paste. The network and the system are traits so the order is
//! tested without either.

use anyhow::Result;

use crate::history::History;
use crate::paste::PasteKey;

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
}

/// A template picked by a shortcut slot.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Template {
    pub id: String,
    pub name: String,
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
    /// The rewrite failed and the raw text was delivered instead.
    pub rewrite_failed: bool,
}

/// Runs one dictation.
pub fn run(
    wav: Vec<u8>,
    template: Option<&Template>,
    paste: PasteKey,
    transcriber: &dyn Transcriber,
    delivery: &dyn Delivery,
    history: &mut History,
    now_ms: u64,
) -> Result<Outcome> {
    let raw = transcriber.transcribe(wav)?.trim().to_string();
    if raw.is_empty() {
        return Ok(Outcome::NoSpeech);
    }
    let entry = history.push(
        now_ms,
        &raw,
        template.map(|template| (template.id.as_str(), template.name.as_str())),
    )?;
    delivery.set_text(&raw)?;
    let mut rewritten = None;
    let mut rewrite_failed = false;
    if let Some(template) = template {
        match transcriber.rewrite(&template.id, &raw) {
            Ok(text) if !text.trim().is_empty() => rewritten = Some(text.trim().to_string()),
            Ok(_) => rewrite_failed = true,
            Err(err) => {
                log::warn!("dictation rewrite failed: {err:#}");
                rewrite_failed = true;
            }
        }
    }
    if let (Some(text), Some(template)) = (&rewritten, template) {
        delivery.set_text(text)?;
        history.set_result(
            entry,
            Some(text),
            Some((template.id.as_str(), template.name.as_str())),
        )?;
    }
    let text = rewritten.clone().unwrap_or_else(|| raw.clone());
    let pasted = paste.injects() && delivery.paste(paste);
    Ok(Outcome::Delivered(Delivered {
        entry,
        raw,
        rewritten,
        text,
        pasted,
        rewrite_failed,
    }))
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
            &fake,
            &fake,
            &mut history,
            1,
        )
        .unwrap();
        let Outcome::Delivered(done) = outcome else {
            panic!("expected a delivery")
        };
        assert_eq!(done.text, "oi time");
        assert!(done.pasted && !done.rewrite_failed);
        assert_eq!(
            *fake.log.borrow(),
            ["transcribe", "set oi time", "paste shift-insert"]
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
            &fake,
            &fake,
            &mut history,
            1,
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
            &fake,
            &fake,
            &mut history,
            1,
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
                &quiet,
                &quiet,
                &mut history,
                1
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
        let Outcome::Delivered(done) =
            run(vec![], None, PasteKey::None, &copy, &copy, &mut history, 2).unwrap()
        else {
            panic!()
        };
        assert!(!done.pasted);
        assert_eq!(*copy.log.borrow(), ["transcribe", "set oi"]);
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
            &fake,
            &fake,
            &mut history,
            1,
        )
        .unwrap() else {
            panic!()
        };
        assert!(!done.pasted);
        assert_eq!(done.text, "oi");
        std::fs::remove_dir_all(dir).ok();
    }
}
