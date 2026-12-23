//! Push-to-talk dictation: hold a shortcut, speak, let go, and the text lands in the focused app.
//!
//! The shortcut layer ([`crate::shortcuts`]) hands this module [`DictationEvent`]s; the session
//! captures a short clip from the microphone, sends it to the server's dictation endpoint, copies
//! the raw text first (a slow rewrite never loses it), rewrites with the slot's template and pastes
//! the result with the configured key, then puts the clipboard text from before back. The order of
//! those steps lives in `eclume_dictation::flow`; here are the pieces that need the system: the
//! microphone, the clipboard, the injected key, the notices, the small window and the commands it
//! calls.
//!
//! A dictation that was not delivered (it failed, or the person cancelled it) leaves its clip in
//! memory for [`eclume_dictation::kept::KEEP_FOR_MS`], so [`retry`] can send it again without
//! speaking again (spec 628). The clip is never written to disk.
//!
//! When a capture starts, a thread of its own asks the server to load the model ([`warm_up`]), and
//! nothing waits for it. Its answer only names a long wait: see [`Stage::LoadingModel`].

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::thread::JoinHandle;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use anyhow::{anyhow, Result};
use eclume_audio_capture::AudioSource;
use eclume_dictation::clip::{self, Clip, Control, Ended, Reading, MAX_CLIP};
use eclume_dictation::cue::{self, Cue};
use eclume_dictation::flow::{self, Cancelled, Delivery, Outcome, Template, Transcriber};
use eclume_dictation::history::{Entry, History};
use eclume_dictation::kept::{Keeper, Kept, KEEP_FOR_MS, UNDO_MIN_MS};
use eclume_dictation::paste::PasteKey;
use eclume_dictation::wav;
use eclume_sync::api::{DictationTemplate, DictationTemplateInput};
use eclume_sync::Client;
use serde::Serialize;
use tauri::{AppHandle, Emitter, Manager, State};

use crate::gnome_extension;
use crate::i18n::{self, Locale, Texts};
use crate::indicator::{self, Notice};
use crate::notify;
use crate::shortcuts::{self, DictationAction, DictationEvent};
use crate::state::AppState;

/// The label of the small dictation window.
pub const WINDOW: &str = "dictation";
/// The event the window listens to: the session's [`Status`].
const CHANGED: &str = "dictation-changed";
/// The event carrying the microphone level: one number from 0 to 1, no audio.
const LEVEL: &str = "dictation-level";
/// The event saying how a dictation ended; it carries no dictated text.
const OUTCOME: &str = "dictation-outcome";
/// The windows that draw the level, and only they get it: unthrottled broadcast events grew
/// WebKit's memory in Handy #1279. The indicator's label is the epic's contract (#630).
const LEVEL_TARGETS: [&str; 2] = [WINDOW, indicator::LABEL];
/// At most 30 level events a second.
const LEVEL_GAP_MS: u64 = 33;
/// A hold shorter than this is a tap: the shortcut then works as start/stop.
const TAP: Duration = Duration::from_millis(400);
/// After the window hides, how long focus takes to return to the app that had it.
const FOCUS_RETURN: Duration = Duration::from_millis(250);
/// How long the focused app has to read the pasted text before the previous clipboard text comes
/// back. The app reads the selection asynchronously; 0 to 600 ms all worked in the GNOME study.
const RESTORE_AFTER: Duration = Duration::from_millis(800);
/// How long a sent clip waits before the wait is named: a loaded model answers in less.
const LOADED_ANSWERS_IN: Duration = Duration::from_secs(2);

/// What the session is doing.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Phase {
    #[default]
    Idle,
    /// The microphone is open and the shortcut is held (or toggled on).
    Recording,
    /// Transcribing, rewriting or pasting: one dictation at a time.
    Working,
}

/// Where the session is inside its phase; none while idle.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Stage {
    /// The microphone is being opened, which can take seconds: words now are lost.
    Opening,
    /// The first audio arrived: the microphone is really listening.
    Listening,
    Transcribing,
    /// Still transcribing, but the model was not loaded when the capture started: the wait is long.
    LoadingModel,
    Rewriting,
    Pasting,
}

/// What the window shows of the session.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Status {
    pub phase: Phase,
    /// 1 is the raw text, 2 to 9 a template slot.
    pub slot: Option<u8>,
    /// The shortcut is being held (it stops on release) rather than toggled.
    pub hold: bool,
    pub stage: Option<Stage>,
    /// When the microphone started listening, in Unix milliseconds: a client draws the elapsed
    /// time as now minus this, and the time left as `max_ms` minus the elapsed.
    pub listening_since_ms: Option<u64>,
    /// The longest clip, in milliseconds.
    pub max_ms: u64,
    /// The slot's template name, once it is known.
    pub template: Option<String>,
}

/// How a dictation ended.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum OutcomeKind {
    /// The text was pasted into the focused app.
    Pasted,
    /// The text waits on the clipboard: the person still has to paste.
    Copied,
    NoSpeech,
    Failed,
    Cancelled,
}

/// The `dictation-outcome` event. It carries no dictated text and no audio.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct OutcomeEvent {
    pub kind: OutcomeKind,
    /// The clip stopped because it reached the cap.
    pub max_duration: bool,
    /// The rewrite failed and the raw text was delivered instead.
    pub rewrite_failed: bool,
    /// The label of the key to press, when the text only waits on the clipboard.
    pub paste_key: Option<String>,
    /// Why it failed.
    pub message: Option<String>,
    /// The clip was kept: the indicator offers "Tentar de novo" (a failure) or "Desfazer" (a
    /// cancel of 5 s or more) and [`retry`] sends it again. The clip itself never leaves memory.
    pub retry: bool,
}

fn outcome_event(
    result: &Result<Outcome>,
    cancelled: bool,
    max_duration: bool,
    paste_key: PasteKey,
    retry: bool,
    locale: Locale,
) -> OutcomeEvent {
    let mut event = OutcomeEvent {
        kind: OutcomeKind::Cancelled,
        max_duration,
        rewrite_failed: false,
        paste_key: None,
        message: None,
        retry,
    };
    if cancelled_outcome(result, cancelled) {
        return event;
    }
    match result {
        Ok(Outcome::NoSpeech) => event.kind = OutcomeKind::NoSpeech,
        Ok(Outcome::Delivered(done)) => {
            event.rewrite_failed = done.rewrite_failed;
            if done.pasted {
                event.kind = OutcomeKind::Pasted;
            } else {
                event.kind = OutcomeKind::Copied;
                event.paste_key = Some(paste_key.label().to_string());
            }
        }
        Err(err) => {
            event.kind = OutcomeKind::Failed;
            event.message = Some(i18n::render(err, locale));
        }
    }
    event
}

/// Whether the dictation ended as a cancel: the person cancelled and nothing was delivered. A
/// delivery (the paste key sent, or the text waiting on the clipboard) stays a delivery whatever
/// the flag says, because the text is already in the app or on the clipboard.
fn cancelled_outcome(result: &Result<Outcome>, flag: bool) -> bool {
    flag && !matches!(result, Ok(Outcome::Delivered(_)))
}

/// Whether the outcome offers a retry: a clip was kept, and a cancelled one is long enough that
/// throwing it away by a slip of the key would cost the person real speech.
fn offers_retry(kept: bool, cancelled: bool, duration_ms: u64) -> bool {
    kept && (!cancelled || duration_ms >= UNDO_MIN_MS)
}

/// Lets a level event through at most once per `gap_ms`; the clock is the caller's.
#[derive(Debug)]
struct Throttle {
    gap_ms: u64,
    last: Option<u64>,
}

impl Throttle {
    fn new(gap_ms: u64) -> Self {
        Self { gap_ms, last: None }
    }

    fn allow(&mut self, now_ms: u64) -> bool {
        match self.last {
            Some(last) if now_ms.saturating_sub(last) < self.gap_ms => false,
            _ => {
                self.last = Some(now_ms);
                true
            }
        }
    }
}

#[derive(Default)]
struct Inner {
    phase: Phase,
    control: Option<Control>,
    hold: bool,
    started: Option<Instant>,
    slot: Option<u8>,
    stage: Option<Stage>,
    listening_since_ms: Option<u64>,
    template: Option<String>,
    /// Set by this session's [`warm_up`] when the server says the model is loading. One per
    /// session: an answer that arrives late reaches the session it was asked for, never the next.
    model_loading: Arc<AtomicBool>,
}

/// The session, managed by the app.
#[derive(Default)]
pub struct Dictation {
    inner: Mutex<Inner>,
    /// Set by [`cancel`] while the phase is Working; cleared when the session goes idle.
    cancelled: AtomicBool,
    /// The last clip that was not delivered, in memory only (spec 628).
    kept: Mutex<Keeper>,
    /// Kept alive: on X11 the copied text is served by the process that owns the selection.
    clipboard: Mutex<Option<arboard::Clipboard>>,
}

fn locked<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

/// Why a retry did not start.
#[derive(Debug, PartialEq, Eq)]
enum NoRetry {
    /// Another dictation is recording or being written.
    Busy,
    /// No clip is kept, or it expired.
    NothingKept,
}

impl Dictation {
    /// Moves the idle session to Working with the kept clip, so a dictation that starts now gets
    /// the busy answer.
    fn begin_retry(&self, now_ms: u64) -> Result<Kept, NoRetry> {
        let mut inner = locked(&self.inner);
        if inner.phase != Phase::Idle {
            return Err(NoRetry::Busy);
        }
        let kept = locked(&self.kept)
            .take(now_ms)
            .ok_or(NoRetry::NothingKept)?;
        // Cleared under the lock that sets Working: a cancel from here on finds Working and stands.
        self.cancelled.store(false, Ordering::SeqCst);
        *inner = Inner {
            phase: Phase::Working,
            slot: Some(kept.slot),
            stage: Some(Stage::Transcribing),
            ..Inner::default()
        };
        Ok(kept)
    }

    /// Moves the session to Working to send a clip. A capture starts it uncancelled, unless the
    /// person cancelled after the capture ended: that cancel stands. A retry is already in
    /// Working, and a cancel that landed since [`Dictation::begin_retry`] stands.
    fn begin_work(&self) {
        let mut inner = locked(&self.inner);
        if inner.phase == Phase::Recording {
            let late_cancel = inner
                .control
                .as_ref()
                .is_some_and(|control| control.is_cancelled());
            self.cancelled.store(late_cancel, Ordering::SeqCst);
        }
        inner.phase = Phase::Working;
        inner.stage = Some(Stage::Transcribing);
        inner.control = None;
    }

    /// Names the wait of the session `model_loading` belongs to, when its model was loading and its
    /// clip is still being transcribed; returns whether the stage changed.
    fn name_model_load(&self, model_loading: &Arc<AtomicBool>) -> bool {
        let mut inner = locked(&self.inner);
        let waiting = inner.phase == Phase::Working
            && inner.stage == Some(Stage::Transcribing)
            && Arc::ptr_eq(&inner.model_loading, model_loading)
            && model_loading.load(Ordering::SeqCst);
        if waiting {
            inner.stage = Some(Stage::LoadingModel);
        }
        waiting
    }

    /// Stops the capture, or marks the dictation being written as cancelled. The capture's
    /// control is signalled under the session lock, so a cancel never slips between the end of
    /// the capture and [`Dictation::begin_work`], which reads it under the same lock.
    fn request_cancel(&self) {
        let inner = locked(&self.inner);
        if let Some(control) = &inner.control {
            control.cancel();
        } else if inner.phase == Phase::Working {
            // The clip is already sent: the delivery drops its result instead of pasting it.
            self.cancelled.store(true, Ordering::SeqCst);
        }
    }
}

/// What a release does to a capture that started `held` ago.
#[derive(Debug, PartialEq, Eq)]
enum Release {
    /// Stop capturing and deliver.
    Stop,
    /// A tap: keep capturing until the shortcut is pressed again.
    BecomeToggle,
}

fn on_release(hold: bool, held_for: Duration) -> Release {
    if hold && held_for < TAP {
        Release::BecomeToggle
    } else {
        Release::Stop
    }
}

/// The template a slot picks: the account's template whose `shortcut` is the slot.
fn template_for_slot(templates: &[DictationTemplate], slot: u8) -> Option<Template> {
    templates
        .iter()
        .find(|template| template.shortcut == Some(slot))
        .map(|template| Template {
            id: template.id.clone(),
            name: template.name.clone(),
        })
}

/// A key of the paste combination, independent of the library that sends it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Chord {
    Control,
    Shift,
    Meta,
}

/// The modifiers and the key (`'v'`, or `None` for Insert) a paste key sends. macOS has no
/// Shift+Insert: every paste key becomes Cmd+V there (plus Shift for Ctrl+Shift+V).
fn chord(key: PasteKey, macos: bool) -> Option<(Vec<Chord>, Option<char>)> {
    let combo = match key {
        PasteKey::None => return None,
        PasteKey::ShiftInsert if !macos => (vec![Chord::Shift], None),
        PasteKey::CtrlV | PasteKey::ShiftInsert if !macos => (vec![Chord::Control], Some('v')),
        PasteKey::CtrlShiftV if !macos => (vec![Chord::Control, Chord::Shift], Some('v')),
        PasteKey::CtrlShiftV => (vec![Chord::Meta, Chord::Shift], Some('v')),
        PasteKey::ShiftInsert | PasteKey::CtrlV => (vec![Chord::Meta], Some('v')),
    };
    Some(combo)
}

/// Whether the system lets the app send keys to other apps: not on Wayland, where only the
/// GNOME Shell extension can.
fn can_inject() -> bool {
    !(cfg!(target_os = "linux") && shortcuts::is_wayland())
}

fn inject(key: PasteKey) -> Result<()> {
    use enigo::{Direction, Enigo, Key, Keyboard, Settings};

    let Some((modifiers, letter)) = chord(key, cfg!(target_os = "macos")) else {
        return Ok(());
    };
    let to_key = |chord: Chord| match chord {
        Chord::Control => Key::Control,
        Chord::Shift => Key::Shift,
        Chord::Meta => Key::Meta,
    };
    let mut enigo = Enigo::new(&Settings::default()).map_err(|err| anyhow!("{err}"))?;
    // The shortcut's own modifiers may still be down: let go of them so the focused app sees
    // exactly the paste combination.
    for held in [Key::Control, Key::Alt, Key::Shift, Key::Meta] {
        let _ = enigo.key(held, Direction::Release);
    }
    std::thread::sleep(Duration::from_millis(30));
    for modifier in &modifiers {
        enigo
            .key(to_key(*modifier), Direction::Press)
            .map_err(|err| anyhow!("{err}"))?;
    }
    let pressed = enigo.key(letter.map_or(Key::Insert, Key::Unicode), Direction::Click);
    for modifier in modifiers.iter().rev() {
        let _ = enigo.key(to_key(*modifier), Direction::Release);
    }
    pressed.map_err(|err| anyhow!("{err}"))
}

impl Dictation {
    /// CLIPBOARD, and PRIMARY where there is one, so Shift+Insert and middle-click agree.
    fn set_clipboard(&self, app: &AppHandle, text: &str) -> Result<()> {
        let mut guard = locked(&self.clipboard);
        let copied = (|| -> Result<()> {
            if guard.is_none() {
                *guard = Some(arboard::Clipboard::new()?);
            }
            let clipboard = guard.as_mut().ok_or_else(|| anyhow!("no clipboard"))?;
            clipboard.set_text(text)?;
            #[cfg(all(unix, not(target_os = "macos")))]
            {
                use arboard::{LinuxClipboardKind, SetExtLinux};
                if let Err(err) = clipboard
                    .set()
                    .clipboard(LinuxClipboardKind::Primary)
                    .text(text.to_string())
                {
                    log::debug!("primary selection not set: {err}");
                }
            }
            Ok(())
        })();
        if let Err(err) = copied {
            log::warn!("clipboard through arboard failed: {err:#}");
            *guard = None;
            use tauri_plugin_clipboard_manager::ClipboardExt;
            app.clipboard()
                .write_text(text.to_string())
                .map_err(|err| anyhow!("{err}"))?;
        }
        Ok(())
    }

    /// The CLIPBOARD text, when it holds text.
    fn clipboard_text(&self) -> Option<String> {
        let mut guard = locked(&self.clipboard);
        if guard.is_none() {
            *guard = arboard::Clipboard::new().ok();
        }
        guard.as_mut()?.get_text().ok()
    }

    /// The PRIMARY selection text, when it holds text; always `None` where there is none.
    #[cfg(all(unix, not(target_os = "macos")))]
    fn primary_text(&self) -> Option<String> {
        use arboard::{GetExtLinux, LinuxClipboardKind};
        let mut guard = locked(&self.clipboard);
        if guard.is_none() {
            *guard = arboard::Clipboard::new().ok();
        }
        guard
            .as_mut()?
            .get()
            .clipboard(LinuxClipboardKind::Primary)
            .text()
            .ok()
    }

    #[cfg(not(all(unix, not(target_os = "macos"))))]
    fn primary_text(&self) -> Option<String> {
        None
    }

    /// Puts `previous` back on PRIMARY while it still holds `copied`: a selection made since wins.
    #[cfg(all(unix, not(target_os = "macos")))]
    fn restore_primary(&self, previous: &str, copied: &str) {
        use arboard::{GetExtLinux, LinuxClipboardKind, SetExtLinux};
        let mut guard = locked(&self.clipboard);
        let Some(clipboard) = guard.as_mut() else {
            return;
        };
        match clipboard
            .get()
            .clipboard(LinuxClipboardKind::Primary)
            .text()
        {
            Ok(current) if current == copied => {
                if let Err(err) = clipboard
                    .set()
                    .clipboard(LinuxClipboardKind::Primary)
                    .text(previous.to_string())
                {
                    log::warn!("could not restore the primary selection: {err}");
                }
            }
            _ => log::debug!("the primary selection changed after the dictation; not restored"),
        }
    }

    #[cfg(not(all(unix, not(target_os = "macos"))))]
    fn restore_primary(&self, _previous: &str, _copied: &str) {}

    /// Empties PRIMARY while it still holds `copied`: a selection made since wins.
    #[cfg(all(unix, not(target_os = "macos")))]
    fn clear_primary(&self, copied: &str) {
        use arboard::{ClearExtLinux, GetExtLinux, LinuxClipboardKind};
        let mut guard = locked(&self.clipboard);
        let Some(clipboard) = guard.as_mut() else {
            return;
        };
        match clipboard
            .get()
            .clipboard(LinuxClipboardKind::Primary)
            .text()
        {
            Ok(current) if current == copied => {
                if let Err(err) = clipboard
                    .clear_with()
                    .clipboard(LinuxClipboardKind::Primary)
                {
                    log::warn!("could not clear the primary selection: {err}");
                }
            }
            _ => log::debug!("the primary selection changed after the dictation; not cleared"),
        }
    }

    #[cfg(not(all(unix, not(target_os = "macos"))))]
    fn clear_primary(&self, _copied: &str) {}

    /// Empties CLIPBOARD while it still holds `copied`: a copy made since wins.
    fn clear_clipboard(&self, copied: &str) {
        let mut guard = locked(&self.clipboard);
        let Some(clipboard) = guard.as_mut() else {
            return;
        };
        match clipboard.get_text() {
            Ok(current) if current == copied => {
                if let Err(err) = clipboard.clear() {
                    log::warn!("could not clear the clipboard: {err}");
                }
            }
            _ => log::debug!("the clipboard changed after the dictation; not cleared"),
        }
    }

    /// Puts `previous` back on CLIPBOARD while it still holds `delivered`: a copy made since wins.
    fn restore_clipboard(&self, previous: &str, delivered: &str) {
        let mut guard = locked(&self.clipboard);
        let Some(clipboard) = guard.as_mut() else {
            return;
        };
        match clipboard.get_text() {
            Ok(current) if current == delivered => {
                if let Err(err) = clipboard.set_text(previous) {
                    log::warn!("could not restore the clipboard: {err}");
                }
            }
            _ => log::debug!("the clipboard changed after the dictation; not restored"),
        }
    }
}

/// Whether the dictation in Working was cancelled.
fn is_cancelled(flag: &AtomicBool) -> bool {
    flag.load(Ordering::SeqCst)
}

/// The transcriber, turned into a [`Cancelled`] error once the person cancelled.
struct GuardedTranscriber<'a> {
    inner: &'a dyn Transcriber,
    cancelled: &'a AtomicBool,
}

impl Transcriber for GuardedTranscriber<'_> {
    fn transcribe(&self, wav: Vec<u8>) -> Result<String> {
        let text = self.inner.transcribe(wav)?;
        if is_cancelled(self.cancelled) {
            return Err(Cancelled.into());
        }
        Ok(text)
    }

    fn rewrite(&self, template_id: &str, text: &str) -> Result<String> {
        let rewritten = self.inner.rewrite(template_id, text)?;
        if is_cancelled(self.cancelled) {
            return Err(Cancelled.into());
        }
        Ok(rewritten)
    }
}

/// The delivery, which writes and pastes nothing once the person cancelled.
struct GuardedDelivery<'a> {
    inner: &'a dyn Delivery,
    cancelled: &'a AtomicBool,
}

impl Delivery for GuardedDelivery<'_> {
    fn set_text(&self, text: &str) -> Result<()> {
        if is_cancelled(self.cancelled) {
            return Err(Cancelled.into());
        }
        self.inner.set_text(text)
    }

    fn paste(&self, key: PasteKey) -> bool {
        !is_cancelled(self.cancelled) && self.inner.paste(key)
    }

    fn get_text(&self) -> Option<String> {
        self.inner.get_text()
    }

    fn restore(&self, previous: &str, delivered: &str) {
        self.inner.restore(previous, delivered);
    }

    fn restore_cancelled(&self, previous: Option<&str>, copied: &str) {
        self.inner.restore_cancelled(previous, copied);
    }

    fn primary_text(&self) -> Option<String> {
        self.inner.primary_text()
    }

    fn restore_primary_cancelled(&self, previous: Option<&str>, copied: &str) {
        self.inner.restore_primary_cancelled(previous, copied);
    }

    fn cancelled(&self) -> bool {
        is_cancelled(self.cancelled)
    }
}

/// The text goes to the clipboard, and the paste key is sent to whatever has focus now.
struct System<'a> {
    app: &'a AppHandle,
}

impl Delivery for System<'_> {
    fn set_text(&self, text: &str) -> Result<()> {
        self.app.state::<Dictation>().set_clipboard(self.app, text)
    }

    fn paste(&self, key: PasteKey) -> bool {
        // On GNOME Wayland the Shell extension types the key; otherwise the app does, where the
        // system allows it.
        if gnome_extension::applies() {
            match gnome_extension::paste(key) {
                Ok(sent) => return sent,
                Err(err) => log::debug!("the GNOME extension could not paste: {err:#}"),
            }
        }
        if !can_inject() {
            return false;
        }
        match inject(key) {
            Ok(()) => true,
            Err(err) => {
                log::warn!("could not send the paste key: {err:#}");
                false
            }
        }
    }

    fn get_text(&self) -> Option<String> {
        self.app.state::<Dictation>().clipboard_text()
    }

    fn restore(&self, previous: &str, delivered: &str) {
        let app = self.app.clone();
        let (previous, delivered) = (previous.to_string(), delivered.to_string());
        std::thread::spawn(move || {
            std::thread::sleep(RESTORE_AFTER);
            app.state::<Dictation>()
                .restore_clipboard(&previous, &delivered);
        });
    }

    fn restore_cancelled(&self, previous: Option<&str>, copied: &str) {
        // At once and on this thread: no paste is waiting, and a quick "Desfazer" must find the
        // clipboard as it was.
        let dictation = self.app.state::<Dictation>();
        match previous {
            Some(previous) => dictation.restore_clipboard(previous, copied),
            None => dictation.clear_clipboard(copied),
        }
    }

    fn primary_text(&self) -> Option<String> {
        self.app.state::<Dictation>().primary_text()
    }

    fn restore_primary_cancelled(&self, previous: Option<&str>, copied: &str) {
        let dictation = self.app.state::<Dictation>();
        match previous {
            Some(previous) => dictation.restore_primary(previous, copied),
            None => dictation.clear_primary(copied),
        }
    }
}

/// The server side of a dictation.
struct Server {
    client: Client,
}

impl Transcriber for Server {
    fn transcribe(&self, wav: Vec<u8>) -> Result<String> {
        Ok(self.client.dictate(wav, "audio/wav", None)?.text)
    }

    fn rewrite(&self, template_id: &str, text: &str) -> Result<String> {
        self.client.rewrite(template_id, text)
    }
}

fn texts(app: &AppHandle) -> &'static Texts {
    app.state::<AppState>()
        .locale()
        .unwrap_or(Locale::En)
        .texts()
}

/// A client for the account, or the notice-ready reason there is none.
fn client(app: &AppHandle) -> Result<Client> {
    let state = app.state::<AppState>();
    let config = state
        .uploader_config()?
        .ok_or_else(|| anyhow!(texts(app).dictation_sign_in))?;
    Client::for_dictation(&config)
}

/// Has the server load the model while the person speaks, on a thread of its own. The dictation
/// never waits for it nor fails with it: a server from before the warm-up answers 404.
fn warm_up(app: &AppHandle) {
    let model_loading = locked(&app.state::<Dictation>().inner)
        .model_loading
        .clone();
    let app = app.clone();
    std::thread::spawn(move || {
        let answer = app
            .state::<AppState>()
            .uploader_config()
            .and_then(|config| config.ok_or_else(|| anyhow!("no account")))
            .and_then(|config| Client::for_warm_up(&config))
            .and_then(|client| client.warm_up_dictation());
        match answer {
            Ok(state) => model_loading.store(state.is_loading(), Ordering::SeqCst),
            Err(err) => log::debug!("dictation warm-up not done: {err:#}"),
        }
    });
}

/// The clip was sent: a wait longer than a loaded model takes is named, when the model was loading.
fn watch_model_load(app: &AppHandle) {
    let model_loading = locked(&app.state::<Dictation>().inner)
        .model_loading
        .clone();
    let app = app.clone();
    std::thread::spawn(move || {
        std::thread::sleep(LOADED_ANSWERS_IN);
        if app.state::<Dictation>().name_model_load(&model_loading) {
            emit_status(&app);
        }
    });
}

fn status(app: &AppHandle) -> Status {
    let dictation = app.state::<Dictation>();
    let inner = locked(&dictation.inner);
    Status {
        phase: inner.phase,
        slot: inner.slot,
        hold: inner.hold,
        stage: inner.stage,
        listening_since_ms: inner.listening_since_ms,
        max_ms: MAX_CLIP.as_millis() as u64,
        template: inner.template.clone(),
    }
}

/// What the session is doing, for the tray; idle before the session is registered.
pub fn phase(app: &AppHandle) -> Phase {
    app.try_state::<Dictation>()
        .map_or(Phase::Idle, |dictation| locked(&dictation.inner).phase)
}

fn emit_status(app: &AppHandle) {
    let status = status(app);
    let phase = status.phase;
    let _ = app.emit(CHANGED, status);
    crate::tray::refresh(app);
    indicator::follow(app, phase);
}

/// Raises a notice unless the indicator already shows it.
fn notice(app: &AppHandle, kind: Notice, title: &str, body: &str) {
    if indicator::notifies(app, kind) {
        notify::info(title, body);
    }
}

/// Moves the working session to `stage`; `template` is the name a rewrite is applying.
fn set_stage(app: &AppHandle, stage: Stage, template: Option<String>) {
    {
        let dictation = app.state::<Dictation>();
        let mut inner = locked(&dictation.inner);
        if inner.phase != Phase::Working {
            return;
        }
        inner.stage = Some(stage);
        if template.is_some() {
            inner.template = template;
        }
    }
    emit_status(app);
}

/// Plays `cue` on a thread of its own, so the capture never waits for the audio output; a device
/// that cannot play is only logged. Returns the cue's length when it was played: nothing plays
/// with the sounds off or while a meeting or voice note is being recorded (the cue would enter it).
fn play_cue(app: &AppHandle, cue: Cue) -> Option<u64> {
    let state = app.state::<AppState>();
    let config = state.dictation_shortcuts().ok()?;
    if !cue::should_play(config.sounds, state.is_recording()) {
        return None;
    }
    let volume = config.sound_volume;
    std::thread::spawn(move || {
        let played = eclume_audio_capture::play_mono(|rate| cue::synthesize(cue, volume, rate));
        if let Err(err) = played {
            log::warn!("dictation cue {cue:?} could not play: {err:#}");
        }
    });
    Some(cue::duration_ms(cue))
}

/// The first audio arrived: the microphone is really listening from now on.
fn mark_listening(app: &AppHandle) {
    {
        let dictation = app.state::<Dictation>();
        let mut inner = locked(&dictation.inner);
        if inner.phase != Phase::Recording {
            return;
        }
        inner.stage = Some(Stage::Listening);
        inner.listening_since_ms = Some(now_ms());
    }
    emit_status(app);
}

fn emit_level(app: &AppHandle, level: f32) {
    for label in LEVEL_TARGETS {
        let _ = app.emit_to(label, LEVEL, level);
    }
}

/// The outcome goes out right before the idle status, so a client sees the result and then idle.
fn end_with(app: &AppHandle, event: &OutcomeEvent) {
    let _ = app.emit(OUTCOME, event);
    set_idle(app);
}

fn set_idle(app: &AppHandle) {
    {
        let dictation = app.state::<Dictation>();
        *locked(&dictation.inner) = Inner::default();
        dictation.cancelled.store(false, Ordering::SeqCst);
    }
    emit_status(app);
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |elapsed| elapsed.as_millis() as u64)
}

fn history(app: &AppHandle) -> Result<History> {
    let dir = app.path().app_data_dir()?;
    let size = app.state::<AppState>().dictation_shortcuts()?.history_size;
    Ok(History::open(&dir, size))
}

/// Registers the session and its handler for the shortcut layer; called during setup, before
/// shortcuts register and before a command line instruction is handled.
pub fn init(app: &AppHandle) {
    app.manage(Dictation::default());
    shortcuts::set_dictation_handler(handle);
}

fn handle(app: &AppHandle, event: DictationEvent) {
    match event {
        DictationEvent::Press(action) => start(app, action, true),
        DictationEvent::Release(action) => release(app, action),
        DictationEvent::Toggle(action) => toggle(app, action),
        DictationEvent::Cancel => cancel(app),
        DictationEvent::Retry => retry(app),
        DictationEvent::OpenWindow => open_window(app),
    }
}

fn enabled(app: &AppHandle) -> bool {
    app.state::<AppState>()
        .dictation_shortcuts()
        .is_ok_and(|config| config.enabled)
}

/// Starts capturing for the action's slot; `hold` is a shortcut whose release is known.
fn start(app: &AppHandle, action: DictationAction, hold: bool) {
    let Some(slot) = action.slot() else { return };
    if !enabled(app) {
        return;
    }
    let control = Control::default();
    {
        let dictation = app.state::<Dictation>();
        let mut inner = locked(&dictation.inner);
        match inner.phase {
            // Key auto-repeat sends the press again while it is held.
            Phase::Recording => return,
            Phase::Working => {
                drop(inner);
                notice(app, Notice::Busy, texts(app).dictation_busy, "");
                return;
            }
            Phase::Idle => {}
        }
        *inner = Inner {
            phase: Phase::Recording,
            control: Some(control.clone()),
            hold,
            started: Some(Instant::now()),
            slot: Some(slot),
            stage: Some(Stage::Opening),
            ..Inner::default()
        };
    }
    warm_up(app);
    // A new dictation replaces the one that was not delivered.
    locked(&app.state::<Dictation>().kept).clear();
    emit_status(app);
    let app = app.clone();
    std::thread::spawn(move || capture(&app, slot, hold, &control));
}

fn release(app: &AppHandle, action: Option<DictationAction>) {
    let dictation = app.state::<Dictation>();
    let mut inner = locked(&dictation.inner);
    if inner.phase != Phase::Recording {
        return;
    }
    if let Some(action) = action {
        if action.slot() != inner.slot {
            return;
        }
    }
    let held_for = inner
        .started
        .map_or(Duration::MAX, |started| started.elapsed());
    match on_release(inner.hold, held_for) {
        Release::Stop => {
            if let Some(control) = &inner.control {
                control.stop();
            }
        }
        Release::BecomeToggle => {
            inner.hold = false;
            drop(inner);
            notice(
                app,
                Notice::ToggleHint,
                texts(app).dictation_recording,
                texts(app).dictation_toggle,
            );
            emit_status(app);
        }
    }
}

fn toggle(app: &AppHandle, action: DictationAction) {
    let phase = locked(&app.state::<Dictation>().inner).phase;
    match phase {
        Phase::Recording => release_now(app),
        Phase::Idle => start(app, action, false),
        Phase::Working => notice(app, Notice::Busy, texts(app).dictation_busy, ""),
    }
}

/// Stops the capture whatever the hold state.
fn release_now(app: &AppHandle) {
    let dictation = app.state::<Dictation>();
    let control = locked(&dictation.inner).control.clone();
    if let Some(control) = control {
        control.stop();
    }
}

/// Esc in the window, the tray or `--dictate-cancel`: discard what is being captured.
pub fn cancel(app: &AppHandle) {
    app.state::<Dictation>().request_cancel();
}

fn open_mic(app: &AppHandle) -> Result<Box<dyn AudioSource>> {
    let state = app.state::<AppState>();
    let choice = state.audio_choice()?;
    // A meeting recording may be running: the platforms' audio servers let both open the
    // microphone, and a refusal here is reported without touching the meeting.
    let mut opened = crate::capture::open_mic(&choice)?;
    opened
        .sources
        .pop()
        .ok_or_else(|| anyhow!(texts(app).dictation_failed))
}

type Templates = JoinHandle<Result<Vec<DictationTemplate>>>;

/// While the person speaks, fetch the account's templates, so a slot costs no extra wait.
fn prefetch_templates(app: &AppHandle, slot: u8) -> Option<Templates> {
    if slot < 2 {
        return None;
    }
    let client = client(app).ok()?;
    Some(std::thread::spawn(move || client.dictation_templates()))
}

fn capture(app: &AppHandle, slot: u8, hold: bool, control: &Control) {
    let mut source = match open_mic(app) {
        Ok(source) => source,
        Err(err) => {
            log::warn!("dictation could not open the microphone: {err:#}");
            play_cue(app, Cue::Error);
            let message = i18n::render(&err, locale(app));
            notice(app, Notice::Failed, texts(app).dictation_failed, &message);
            end_with(
                app,
                &OutcomeEvent {
                    kind: OutcomeKind::Failed,
                    max_duration: false,
                    rewrite_failed: false,
                    paste_key: None,
                    message: Some(message),
                    retry: false,
                },
            );
            return;
        }
    };
    let templates = prefetch_templates(app, slot);
    if app
        .get_webview_window(WINDOW)
        .is_none_or(|window| !window.is_visible().unwrap_or(false))
    {
        let texts = texts(app);
        notice(
            app,
            Notice::Start,
            texts.dictation_recording,
            if hold {
                texts.dictation_hold
            } else {
                texts.dictation_toggle
            },
        );
    }
    let mut throttle = Throttle::new(LEVEL_GAP_MS);
    // The start cue is heard by the microphone: what was captured while it played is zeroed.
    let mut muted: Option<(u64, u64)> = None;
    let mut clip = clip::record(&mut *source, control, MAX_CLIP, &mut |reading: Reading| {
        if reading.first {
            mark_listening(app);
            muted = play_cue(app, Cue::Start).map(|cue_ms| (reading.captured_ms, cue_ms));
        }
        if throttle.allow(now_ms()) {
            emit_level(app, reading.level);
        }
    });
    drop(source);
    if let Some((from_ms, cue_ms)) = muted {
        cue::mute_window(&mut clip.samples, wav::RATE, from_ms, cue_ms);
    }
    // A cancel that landed after `record` returned (the #639 window) is still a cancel: no stop
    // cue, a Cancelled outcome and the clip kept for Undo.
    finish(app, slot, clip.honoring_cancel(control), templates);
}

fn locale(app: &AppHandle) -> Locale {
    app.state::<AppState>().locale().unwrap_or(Locale::En)
}

fn finish(app: &AppHandle, slot: u8, clip: Clip, templates: Option<Templates>) {
    if let Some(cue) = cue::cue_for_capture(clip.ended, clip.is_usable()) {
        play_cue(app, cue);
    }
    if !clip.is_usable() {
        let cancelled = clip.ended == Ended::Cancelled;
        if !cancelled {
            log::info!(
                "dictation clip too short ({} ms), discarded",
                clip.duration_ms()
            );
        }
        let kind = if cancelled {
            OutcomeKind::Cancelled
        } else {
            OutcomeKind::NoSpeech
        };
        let duration_ms = clip.duration_ms();
        // A cancelled capture keeps what was said, so a slip of the Esc key can be undone.
        let kept = cancelled && keep(app, clip, slot);
        end_with(
            app,
            &OutcomeEvent {
                kind,
                max_duration: false,
                rewrite_failed: false,
                paste_key: None,
                message: None,
                retry: offers_retry(kept, cancelled, duration_ms),
            },
        );
        return;
    }
    work(app, slot, clip, templates);
}

/// Sends a usable clip to the server and delivers the text. A clip that was not delivered stays
/// in memory for [`retry`]; a delivered one (or one with no speech) is dropped.
fn work(app: &AppHandle, slot: u8, clip: Clip, templates: Option<Templates>) {
    app.state::<Dictation>().begin_work();
    emit_status(app);
    let result = deliver(app, slot, &clip, templates);
    let cancelled = cancelled_outcome(&result, is_cancelled(&app.state::<Dictation>().cancelled));
    let config = app
        .state::<AppState>()
        .dictation_shortcuts()
        .unwrap_or_default();
    let max_duration = clip.ended == Ended::MaxDuration;
    let duration_ms = clip.duration_ms();
    if let Some(cue) = cue::cue_for_result(
        result.is_err(),
        matches!(result, Ok(Outcome::NoSpeech)),
        cancelled,
    ) {
        play_cue(app, cue);
    }
    let kept = if result.is_err() {
        keep(app, clip, slot)
    } else {
        locked(&app.state::<Dictation>().kept).clear();
        false
    };
    end_with(
        app,
        &outcome_event(
            &result,
            cancelled,
            max_duration,
            config.paste_key,
            offers_retry(kept, cancelled, duration_ms),
            locale(app),
        ),
    );
    if cancelled {
        // Discarded silently, like a cancelled capture.
        log::info!("dictation cancelled while working; result discarded");
        let _ = app.emit("dictation-history-changed", ());
        return;
    }
    let texts = texts(app);
    match result {
        Ok(Outcome::NoSpeech) => notice(app, Notice::NoSpeech, texts.dictation_no_speech, ""),
        Ok(Outcome::Delivered(done)) => {
            if done.rewrite_failed {
                notice(
                    app,
                    Notice::RewriteFailed,
                    texts.dictation_rewrite_failed,
                    "",
                );
            }
            if !done.pasted {
                // The person still has to paste: this notice is never turned off.
                let body = i18n::fill(
                    texts.dictation_copied_body,
                    &[("key", config.paste_key.label())],
                );
                notice(app, Notice::Copied, texts.dictation_copied, &body);
            } else if config.notify_ready {
                let body = if done.restored {
                    texts.dictation_pasted_restored
                } else {
                    texts.dictation_pasted_kept
                };
                notice(app, Notice::Pasted, texts.dictation_pasted, body);
            }
        }
        Err(err) => {
            log::warn!("dictation failed: {err:#}");
            notice(
                app,
                Notice::Failed,
                texts.dictation_failed,
                &i18n::render(&err, locale(app)),
            );
        }
    }
    let _ = app.emit("dictation-history-changed", ());
}

/// Keeps an undelivered clip in memory (never on disk) and arms its expiry; whether it was kept.
fn keep(app: &AppHandle, clip: Clip, slot: u8) -> bool {
    let kept = locked(&app.state::<Dictation>().kept).keep(clip, slot, now_ms());
    if kept {
        let app = app.clone();
        std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(KEEP_FOR_MS));
            // A clip kept later has its own clock: only an expired one goes.
            let expired = locked(&app.state::<Dictation>().kept).expire(now_ms());
            if expired {
                crate::tray::refresh(&app);
            }
        });
    }
    kept
}

/// Whether a clip is waiting to be retried, for the tray.
pub fn has_kept(app: &AppHandle) -> bool {
    app.try_state::<Dictation>()
        .is_some_and(|dictation| locked(&dictation.kept).has(now_ms()))
}

/// Dictation turned off in the settings: the kept clip goes with it.
pub fn forget_if_disabled(app: &AppHandle) {
    if !enabled(app) {
        if let Some(dictation) = app.try_state::<Dictation>() {
            locked(&dictation.kept).clear();
        }
    }
}

/// The retry button, `--dictate-retry` or the tray: sends the kept clip again through the same
/// path, with the same slot (its template is looked up again), history and paste rules.
pub fn retry(app: &AppHandle) {
    if !enabled(app) {
        return;
    }
    let kept = match app.state::<Dictation>().begin_retry(now_ms()) {
        Ok(kept) => kept,
        Err(NoRetry::Busy) => {
            notice(app, Notice::Busy, texts(app).dictation_busy, "");
            return;
        }
        Err(NoRetry::NothingKept) => {
            notify::info(texts(app).dictation_nothing_to_retry, "");
            return;
        }
    };
    // A tray click or the command runs on the caller's thread: the keyring read and the template
    // lookup wait on this one instead.
    let app = app.clone();
    std::thread::spawn(move || {
        emit_status(&app);
        // The clip itself loads the model; this answer names the wait.
        warm_up(&app);
        let templates = prefetch_templates(&app, kept.slot);
        work(&app, kept.slot, kept.clip, templates);
    });
}

fn deliver(
    app: &AppHandle,
    slot: u8,
    clip: &Clip,
    templates: Option<Templates>,
) -> Result<Outcome> {
    let server = Server {
        client: client(app)?,
    };
    let dictation = app.state::<Dictation>();
    let cancelled = &dictation.cancelled;
    let transcriber = GuardedTranscriber {
        inner: &server,
        cancelled,
    };
    let system = System { app };
    let delivery = GuardedDelivery {
        inner: &system,
        cancelled,
    };
    let config = app.state::<AppState>().dictation_shortcuts()?;
    let template = match templates {
        None => None,
        Some(handle) => {
            let listed = handle
                .join()
                .map_err(|_| anyhow!("the template lookup panicked"))
                .and_then(|result| result);
            match listed {
                Ok(templates) => {
                    let found = template_for_slot(&templates, slot);
                    if found.is_none() {
                        notice(
                            app,
                            Notice::NoTemplate,
                            &i18n::fill(
                                texts(app).dictation_no_template,
                                &[("slot", &slot.to_string())],
                            ),
                            "",
                        );
                    }
                    found
                }
                Err(err) => {
                    log::warn!("could not list the dictation templates: {err:#}");
                    None
                }
            }
        }
    };
    let mut history = history(app)?;
    flow::run(
        clip.to_wav(),
        template.as_ref(),
        config.paste_key,
        config.restore_clipboard,
        &transcriber,
        &delivery,
        &mut history,
        now_ms(),
        &mut |stage| match stage {
            flow::Stage::Transcribing => {
                set_stage(app, Stage::Transcribing, None);
                watch_model_load(app);
            }
            flow::Stage::Rewriting(name) => set_stage(app, Stage::Rewriting, Some(name)),
            flow::Stage::Pasting => set_stage(app, Stage::Pasting, None),
        },
    )
}

/// Shows the small window, near the clock where the system lets an app place it.
pub fn open_window(app: &AppHandle) {
    let window = match app.get_webview_window(WINDOW) {
        Some(window) => window,
        None => {
            let built = tauri::WebviewWindowBuilder::new(
                app,
                WINDOW,
                tauri::WebviewUrl::App("dictation.html".into()),
            )
            .title("eclume · ditado")
            .inner_size(420.0, 520.0)
            .decorations(false)
            .always_on_top(true)
            .skip_taskbar(true)
            .resizable(false)
            .visible(false)
            .build();
            match built {
                Ok(window) => window,
                Err(err) => {
                    log::error!("could not open the dictation window: {err}");
                    return;
                }
            }
        }
    };
    place_near_clock(app, &window);
    let _ = window.show();
    let _ = window.set_focus();
}

/// Top-right of the primary screen (where the clock and tray are on GNOME and macOS), bottom-right
/// on Windows. Wayland ignores the position; the GNOME Shell extension anchors it there.
fn place_near_clock(app: &AppHandle, window: &tauri::WebviewWindow) {
    let Ok(Some(monitor)) = app.primary_monitor() else {
        return;
    };
    let Ok(size) = window.outer_size() else {
        return;
    };
    let scale = monitor.scale_factor();
    let margin = (12.0 * scale) as i32;
    let x = monitor.position().x + monitor.size().width as i32 - size.width as i32 - margin;
    let y = if cfg!(target_os = "windows") {
        monitor.position().y + monitor.size().height as i32
            - size.height as i32
            - (56.0 * scale) as i32
    } else {
        monitor.position().y + (40.0 * scale) as i32
    };
    let _ = window.set_position(tauri::PhysicalPosition::new(x, y));
}

fn to_js<T>(result: Result<T>) -> Result<T, String> {
    result.map_err(|err| format!("{err:#}"))
}

#[tauri::command]
pub fn dictation_status(app: AppHandle) -> Status {
    status(&app)
}

#[tauri::command]
pub fn dictation_history(app: AppHandle) -> Result<Vec<Entry>, String> {
    to_js(history(&app).map(|history| history.entries().to_vec()))
}

#[tauri::command]
pub fn dictation_clear_history(app: AppHandle) -> Result<(), String> {
    to_js(history(&app).and_then(|mut history| history.clear()))
}

#[tauri::command(async)]
pub fn dictation_templates(app: AppHandle) -> Result<Vec<DictationTemplate>, String> {
    to_js(client(&app).and_then(|client| client.dictation_templates()))
}

/// Creates a template, or saves `id`; the slot (`shortcut`) is the server's to keep unique.
#[tauri::command(async)]
pub fn dictation_save_template(
    app: AppHandle,
    id: Option<String>,
    name: String,
    instruction: String,
    shortcut: Option<u8>,
) -> Result<DictationTemplate, String> {
    let input = DictationTemplateInput {
        name,
        instruction,
        shortcut,
    };
    to_js(client(&app).and_then(|client| match id {
        Some(id) => client.update_dictation_template(&id, &input),
        None => client.create_dictation_template(&input),
    }))
}

#[tauri::command(async)]
pub fn dictation_delete_template(app: AppHandle, id: String) -> Result<(), String> {
    to_js(client(&app).and_then(|client| client.delete_dictation_template(&id)))
}

/// Rewrites a history entry's raw text with another template.
#[tauri::command(async)]
pub fn dictation_apply(app: AppHandle, entry: u64, template_id: String) -> Result<Entry, String> {
    to_js((|| {
        let mut history = history(&app)?;
        let raw = history
            .get(entry)
            .map(|found| found.raw.clone())
            .ok_or_else(|| anyhow!("ditado não encontrado"))?;
        let client = client(&app)?;
        let name = client
            .dictation_templates()?
            .into_iter()
            .find(|template| template.id == template_id)
            .map(|template| template.name)
            .ok_or_else(|| anyhow!("modelo não encontrado"))?;
        let text = client.rewrite(&template_id, &raw)?;
        history.set_result(entry, Some(&text), Some((&template_id, &name)))?;
        history
            .get(entry)
            .cloned()
            .ok_or_else(|| anyhow!("ditado não encontrado"))
    })())
}

#[tauri::command(async)]
pub fn dictation_copy(
    app: AppHandle,
    dictation: State<'_, Dictation>,
    text: String,
) -> Result<(), String> {
    to_js(dictation.set_clipboard(&app, &text))
}

/// "Paste again": hides the window so focus returns to the app behind it, copies and pastes.
#[tauri::command(async)]
pub fn dictation_paste(
    app: AppHandle,
    dictation: State<'_, Dictation>,
    text: String,
) -> Result<bool, String> {
    if let Some(window) = app.get_webview_window(WINDOW) {
        let _ = window.hide();
        std::thread::sleep(FOCUS_RETURN);
    }
    let key = app
        .state::<AppState>()
        .dictation_shortcuts()
        .map_or(PasteKey::default(), |config| config.paste_key);
    to_js(dictation.set_clipboard(&app, &text))?;
    Ok(System { app: &app }.paste(key))
}

#[tauri::command]
pub fn dictation_cancel(app: AppHandle) {
    cancel(&app);
}

#[tauri::command]
pub fn dictation_retry(app: AppHandle) {
    retry(&app);
}

#[tauri::command]
pub fn dictation_open_window(app: AppHandle) {
    open_window(&app);
}

#[tauri::command]
pub fn dictation_close_window(app: AppHandle) {
    if let Some(window) = app.get_webview_window(WINDOW) {
        let _ = window.hide();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn template(id: &str, shortcut: Option<u8>) -> DictationTemplate {
        DictationTemplate {
            id: id.into(),
            name: format!("modelo {id}"),
            instruction: "Reescreva".into(),
            shortcut,
            position: 0,
        }
    }

    #[test]
    fn dictation_a_tap_becomes_a_toggle_and_a_hold_stops() {
        assert_eq!(
            on_release(true, Duration::from_millis(120)),
            Release::BecomeToggle
        );
        assert_eq!(on_release(true, Duration::from_millis(400)), Release::Stop);
        assert_eq!(on_release(true, Duration::from_secs(5)), Release::Stop);
        // A toggled capture (no release known) never converts again.
        assert_eq!(on_release(false, Duration::from_millis(10)), Release::Stop);
    }

    #[test]
    fn dictation_slot_picks_the_template_with_that_shortcut() {
        let templates = [
            template("a", Some(2)),
            template("b", None),
            template("c", Some(5)),
        ];
        let picked = template_for_slot(&templates, 5).unwrap();
        assert_eq!(
            (picked.id.as_str(), picked.name.as_str()),
            ("c", "modelo c")
        );
        assert_eq!(template_for_slot(&templates, 3), None);
        assert_eq!(template_for_slot(&[], 2), None);
    }

    #[test]
    fn dictation_paste_keys_map_to_the_chord_sent() {
        assert_eq!(
            chord(PasteKey::ShiftInsert, false),
            Some((vec![Chord::Shift], None))
        );
        assert_eq!(
            chord(PasteKey::CtrlV, false),
            Some((vec![Chord::Control], Some('v')))
        );
        assert_eq!(
            chord(PasteKey::CtrlShiftV, false),
            Some((vec![Chord::Control, Chord::Shift], Some('v')))
        );
        assert_eq!(chord(PasteKey::None, false), None);
        // macOS has no Shift+Insert: every paste key is a Cmd chord.
        assert_eq!(
            chord(PasteKey::ShiftInsert, true),
            Some((vec![Chord::Meta], Some('v')))
        );
        assert_eq!(
            chord(PasteKey::CtrlShiftV, true),
            Some((vec![Chord::Meta, Chord::Shift], Some('v')))
        );
        assert_eq!(chord(PasteKey::None, true), None);
    }

    #[test]
    fn dictation_status_is_what_the_window_reads() {
        let status = Status {
            phase: Phase::Recording,
            slot: Some(2),
            hold: true,
            stage: Some(Stage::Listening),
            listening_since_ms: Some(1_700_000_000_000),
            max_ms: 100_000,
            template: Some("E-mail".into()),
        };
        assert_eq!(
            serde_json::to_value(&status).unwrap(),
            serde_json::json!({
                "phase": "recording",
                "slot": 2,
                "hold": true,
                "stage": "listening",
                "listening_since_ms": 1_700_000_000_000_u64,
                "max_ms": 100_000,
                "template": "E-mail"
            })
        );
        let idle = Status {
            phase: Phase::Idle,
            slot: None,
            hold: false,
            stage: None,
            listening_since_ms: None,
            max_ms: 100_000,
            template: None,
        };
        assert_eq!(
            serde_json::to_value(&idle).unwrap(),
            serde_json::json!({
                "phase": "idle",
                "slot": null,
                "hold": false,
                "stage": null,
                "listening_since_ms": null,
                "max_ms": 100_000,
                "template": null
            })
        );
        for (stage, name) in [
            (Stage::Opening, "opening"),
            (Stage::Transcribing, "transcribing"),
            (Stage::LoadingModel, "loading_model"),
            (Stage::Rewriting, "rewriting"),
            (Stage::Pasting, "pasting"),
        ] {
            assert_eq!(
                serde_json::to_value(stage).unwrap(),
                serde_json::json!(name)
            );
        }
        assert_eq!(Phase::default(), Phase::Idle);
        assert_eq!(
            serde_json::to_value(Phase::Working).unwrap(),
            serde_json::json!("working")
        );
    }

    #[test]
    fn dictation_level_events_are_throttled_to_30_a_second() {
        let mut throttle = Throttle::new(LEVEL_GAP_MS);
        assert!(throttle.allow(1_000), "the first one goes through");
        assert!(!throttle.allow(1_010));
        assert!(!throttle.allow(1_032));
        assert!(throttle.allow(1_033), "the gap is over");
        assert!(!throttle.allow(1_040));
        assert!(throttle.allow(2_000));
        assert!(
            !throttle.allow(1_900),
            "a clock that went back never floods"
        );
        let mut second = Throttle::new(LEVEL_GAP_MS);
        let passed = (0..1_000).filter(|ms| second.allow(*ms)).count();
        assert!(passed <= 31, "{passed} events in one second");
    }

    fn delivered(pasted: bool, rewrite_failed: bool) -> Result<Outcome> {
        Ok(Outcome::Delivered(flow::Delivered {
            entry: 1,
            raw: "texto ditado secreto".into(),
            rewritten: None,
            text: "texto ditado secreto".into(),
            pasted,
            restored: false,
            rewrite_failed,
        }))
    }

    #[test]
    fn dictation_outcome_says_how_it_ended_and_never_carries_the_text() {
        let key = PasteKey::CtrlShiftV;
        let pasted = outcome_event(
            &delivered(true, false),
            false,
            false,
            key,
            false,
            Locale::En,
        );
        assert_eq!(pasted.kind, OutcomeKind::Pasted);
        assert_eq!(pasted.paste_key, None);

        let copied = outcome_event(&delivered(false, true), false, true, key, false, Locale::En);
        assert_eq!(copied.kind, OutcomeKind::Copied);
        assert!(copied.rewrite_failed && copied.max_duration);
        assert_eq!(copied.paste_key.as_deref(), Some("Ctrl+Shift+V"));

        let quiet = outcome_event(&Ok(Outcome::NoSpeech), false, false, key, false, Locale::En);
        assert_eq!(quiet.kind, OutcomeKind::NoSpeech);

        let failed = outcome_event(
            &Err(anyhow!("servidor fora")),
            false,
            false,
            key,
            true,
            Locale::En,
        );
        assert_eq!(failed.kind, OutcomeKind::Failed);
        assert_eq!(failed.message.as_deref(), Some("servidor fora"));
        assert!(
            failed.retry,
            "a failure that kept its clip offers the retry"
        );

        let game = outcome_event(
            &Err(eclume_sync::HostInUse::new("o servidor respondeu 503 (host_in_use)").into()),
            false,
            false,
            key,
            true,
            Locale::En,
        );
        assert_eq!(
            game.message.as_deref(),
            Some(Locale::En.texts().dictation_host_in_use)
        );
        assert!(game.retry, "the clip waits for the game to end");

        let cancelled = outcome_event(&Err(Cancelled.into()), true, false, key, true, Locale::En);
        assert_eq!(cancelled.kind, OutcomeKind::Cancelled);

        for event in [&pasted, &copied, &quiet, &failed, &cancelled] {
            let json = serde_json::to_string(event).unwrap();
            assert!(
                !json.contains("secreto"),
                "the event leaks the text: {json}"
            );
        }
        assert_eq!(
            serde_json::to_value(&copied).unwrap(),
            serde_json::json!({
                "kind": "copied",
                "max_duration": true,
                "rewrite_failed": true,
                "paste_key": "Ctrl+Shift+V",
                "message": null,
                "retry": false
            })
        );
    }

    #[test]
    fn dictation_retry_is_offered_for_a_kept_clip_and_a_cancel_worth_undoing() {
        // A failure that kept its clip always offers the retry.
        assert!(offers_retry(true, false, 1_000));
        // Nothing kept, nothing to offer.
        assert!(!offers_retry(false, false, 60_000));
        assert!(!offers_retry(false, true, 60_000));
        // A cancel offers "Desfazer" only from 5 s on.
        assert!(!offers_retry(true, true, UNDO_MIN_MS - 1));
        assert!(offers_retry(true, true, UNDO_MIN_MS));
    }

    /// Where the fake sets the cancel flag, as the ✕ arriving at that moment would.
    #[derive(Clone, Copy, PartialEq, Eq)]
    enum CancelAt {
        Never,
        Transcribe,
        Rewrite,
        /// Once the text is on the clipboard, right before the paste key.
        AfterCopy,
        /// Right after the paste key was sent.
        AfterPaste,
    }

    struct Fake {
        text: &'static str,
        log: std::cell::RefCell<Vec<String>>,
        flag: &'static AtomicBool,
        cancel_at: std::cell::Cell<CancelAt>,
        /// The system clipboard's text.
        clipboard: std::cell::RefCell<Option<String>>,
        /// What each dictation read as "the clipboard from before".
        before: std::cell::RefCell<Vec<Option<String>>>,
        /// A text the person copies while the template is being applied.
        copied_while_rewriting: std::cell::Cell<Option<&'static str>>,
    }

    impl Fake {
        fn land(&self, at: CancelAt) {
            if self.cancel_at.get() == at {
                self.flag.store(true, Ordering::SeqCst);
            }
        }
    }

    impl Transcriber for Fake {
        fn transcribe(&self, _wav: Vec<u8>) -> Result<String> {
            self.land(CancelAt::Transcribe);
            Ok(self.text.into())
        }

        fn rewrite(&self, _id: &str, text: &str) -> Result<String> {
            if let Some(copy) = self.copied_while_rewriting.get() {
                *self.clipboard.borrow_mut() = Some(copy.to_string());
            }
            self.land(CancelAt::Rewrite);
            Ok(format!("Prezados, {text}"))
        }
    }

    impl Delivery for Fake {
        fn set_text(&self, text: &str) -> Result<()> {
            self.log.borrow_mut().push(format!("set {text}"));
            *self.clipboard.borrow_mut() = Some(text.to_string());
            self.land(CancelAt::AfterCopy);
            Ok(())
        }

        fn paste(&self, _key: PasteKey) -> bool {
            self.log.borrow_mut().push("paste".into());
            self.land(CancelAt::AfterPaste);
            true
        }

        fn get_text(&self) -> Option<String> {
            let text = self.clipboard.borrow().clone();
            self.before.borrow_mut().push(text.clone());
            text
        }

        fn restore(&self, _previous: &str, _delivered: &str) {}

        fn restore_cancelled(&self, previous: Option<&str>, copied: &str) {
            let mut clipboard = self.clipboard.borrow_mut();
            if clipboard.as_deref() == Some(copied) {
                *clipboard = previous.map(str::to_string);
            }
        }
    }

    fn run_guarded(
        name: &str,
        flag: &'static AtomicBool,
        cancel_at: CancelAt,
        template: Option<&Template>,
    ) -> (usize, Vec<String>, Result<Outcome>) {
        let dir = std::env::temp_dir().join(format!("eclume-cancel-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let mut history = History::open(&dir, 20);
        let fake = Fake {
            text: "oi time",
            log: Default::default(),
            flag,
            cancel_at: std::cell::Cell::new(cancel_at),
            clipboard: std::cell::RefCell::new(Some("antes".into())),
            before: Default::default(),
            copied_while_rewriting: Default::default(),
        };
        let transcriber = GuardedTranscriber {
            inner: &fake,
            cancelled: flag,
        };
        let delivery = GuardedDelivery {
            inner: &fake,
            cancelled: flag,
        };
        let outcome = flow::run(
            vec![],
            template,
            PasteKey::ShiftInsert,
            false,
            &transcriber,
            &delivery,
            &mut history,
            1,
            &mut |_| {},
        );
        let entries = history.entries().len();
        let log = fake.log.borrow().clone();
        let _ = std::fs::remove_dir_all(&dir);
        (entries, log, outcome)
    }

    #[test]
    fn dictation_cancelled_while_working_pastes_and_saves_nothing() {
        static FLAG: AtomicBool = AtomicBool::new(false);
        let (entries, log, outcome) = run_guarded("mid", &FLAG, CancelAt::Transcribe, None);
        assert!(outcome.is_err(), "a cancelled dictation ends as an error");
        assert!(outcome.unwrap_err().downcast_ref::<Cancelled>().is_some());
        assert_eq!(entries, 0, "nothing goes to the history");
        assert!(log.is_empty(), "nothing is copied or pasted: {log:?}");
    }

    #[test]
    fn dictation_not_cancelled_still_delivers() {
        static FLAG: AtomicBool = AtomicBool::new(false);
        let (entries, log, outcome) = run_guarded("ok", &FLAG, CancelAt::Never, None);
        assert!(matches!(outcome, Ok(Outcome::Delivered(_))));
        assert_eq!(entries, 1);
        assert_eq!(log, ["set oi time", "paste"]);
    }

    #[test]
    fn dictation_cancelled_while_rewriting_keeps_the_clip_and_offers_undo() {
        static FLAG: AtomicBool = AtomicBool::new(false);
        let email = Template {
            id: "t1".into(),
            name: "E-mail".into(),
        };
        let (_, log, outcome) = run_guarded("rewrite", &FLAG, CancelAt::Rewrite, Some(&email));
        assert!(
            outcome.as_ref().is_err_and(|err| err.is::<Cancelled>()),
            "a cancel while rewriting is a cancel, never a failed rewrite: {outcome:?}"
        );
        assert_eq!(
            log,
            ["set oi time"],
            "the rewrite is neither copied nor pasted"
        );
        // `work` keeps the clip of an error and offers "Desfazer" from 5 s on.
        let event = outcome_event(
            &outcome,
            true,
            false,
            PasteKey::ShiftInsert,
            offers_retry(outcome.is_err(), true, UNDO_MIN_MS),
            Locale::En,
        );
        assert_eq!(event.kind, OutcomeKind::Cancelled);
        assert!(event.retry);
    }

    #[test]
    fn dictation_cancelled_right_before_the_paste_keeps_the_clip() {
        static FLAG: AtomicBool = AtomicBool::new(false);
        let (_, log, outcome) = run_guarded("paste", &FLAG, CancelAt::AfterCopy, None);
        assert!(
            outcome.as_ref().is_err_and(|err| err.is::<Cancelled>()),
            "a paste key the cancel held back is a cancel: {outcome:?}"
        );
        assert_eq!(log, ["set oi time"], "the paste key is not sent");
    }

    /// One dictation through the session's guards, over a history and a clipboard the caller keeps.
    fn guarded_run(
        fake: &Fake,
        history: &mut History,
        template: Option<&Template>,
        now_ms: u64,
    ) -> Result<Outcome> {
        let transcriber = GuardedTranscriber {
            inner: fake,
            cancelled: fake.flag,
        };
        let delivery = GuardedDelivery {
            inner: fake,
            cancelled: fake.flag,
        };
        flow::run(
            vec![],
            template,
            PasteKey::ShiftInsert,
            true,
            &transcriber,
            &delivery,
            history,
            now_ms,
            &mut |_| {},
        )
    }

    fn guarded_fake(flag: &'static AtomicBool, cancel_at: CancelAt) -> Fake {
        flag.store(false, Ordering::SeqCst);
        Fake {
            text: "oi time",
            log: Default::default(),
            flag,
            cancel_at: std::cell::Cell::new(cancel_at),
            clipboard: std::cell::RefCell::new(Some("antes".into())),
            before: Default::default(),
            copied_while_rewriting: Default::default(),
        }
    }

    fn email() -> Template {
        Template {
            id: "t1".into(),
            name: "E-mail".into(),
        }
    }

    #[test]
    fn dictation_cancelled_while_working_leaves_no_history_and_the_clipboard_as_it_was() {
        let email = email();
        for (name, at, template) in [
            ("leave-rewrite", CancelAt::Rewrite, Some(&email)),
            ("leave-paste", CancelAt::AfterCopy, None),
        ] {
            static FLAG: AtomicBool = AtomicBool::new(false);
            let dir = std::env::temp_dir().join(format!("eclume-{name}-{}", std::process::id()));
            let _ = std::fs::remove_dir_all(&dir);
            let mut history = History::open(&dir, 20);
            let fake = guarded_fake(&FLAG, at);
            let outcome = guarded_run(&fake, &mut history, template, 1);
            assert!(outcome.is_err_and(|err| err.is::<Cancelled>()), "{name}");
            assert!(history.entries().is_empty(), "{name}: nothing is saved");
            assert_eq!(
                fake.clipboard.borrow().as_deref(),
                Some("antes"),
                "{name}: the clipboard text from before is back"
            );
            let _ = std::fs::remove_dir_all(&dir);
        }
    }

    #[test]
    fn dictation_cancelled_with_no_clipboard_text_before_leaves_it_empty() {
        let email = email();
        for (name, at, template) in [
            ("empty-rewrite", CancelAt::Rewrite, Some(&email)),
            ("empty-paste", CancelAt::AfterCopy, None),
        ] {
            static FLAG: AtomicBool = AtomicBool::new(false);
            let dir = std::env::temp_dir().join(format!("eclume-{name}-{}", std::process::id()));
            let _ = std::fs::remove_dir_all(&dir);
            let mut history = History::open(&dir, 20);
            let fake = guarded_fake(&FLAG, at);
            *fake.clipboard.borrow_mut() = None;
            let outcome = guarded_run(&fake, &mut history, template, 1);
            assert!(outcome.is_err_and(|err| err.is::<Cancelled>()), "{name}");
            assert!(history.entries().is_empty(), "{name}: nothing is saved");
            assert_eq!(
                fake.clipboard.borrow().as_deref(),
                None,
                "{name}: the cancelled text is not left on the clipboard"
            );
            let _ = std::fs::remove_dir_all(&dir);
        }
    }

    #[test]
    fn dictation_a_copy_made_during_a_cancelled_dictation_is_kept() {
        static FLAG: AtomicBool = AtomicBool::new(false);
        let dir = std::env::temp_dir().join(format!("eclume-kept-copy-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let mut history = History::open(&dir, 20);
        let fake = guarded_fake(&FLAG, CancelAt::Rewrite);
        *fake.clipboard.borrow_mut() = None;
        fake.copied_while_rewriting.set(Some("copiado depois"));
        let outcome = guarded_run(&fake, &mut history, Some(&email()), 1);
        assert!(outcome.is_err_and(|err| err.is::<Cancelled>()));
        assert_eq!(
            fake.clipboard.borrow().as_deref(),
            Some("copiado depois"),
            "a copy made since the dictation started is never cleared"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn dictation_delivered_with_no_clipboard_text_before_keeps_its_text() {
        static FLAG: AtomicBool = AtomicBool::new(false);
        let dir = std::env::temp_dir().join(format!("eclume-kept-text-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let mut history = History::open(&dir, 20);
        let fake = guarded_fake(&FLAG, CancelAt::Never);
        *fake.clipboard.borrow_mut() = None;
        let outcome = guarded_run(&fake, &mut history, None, 1);
        assert!(matches!(outcome, Ok(Outcome::Delivered(_))));
        assert_eq!(
            fake.clipboard.borrow().as_deref(),
            Some("oi time"),
            "a delivered dictation stays on the clipboard"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn dictation_undo_after_a_cancel_leaves_one_entry_and_restores_the_original_clipboard() {
        static FLAG: AtomicBool = AtomicBool::new(false);
        let dir = std::env::temp_dir().join(format!("eclume-undo-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let mut history = History::open(&dir, 20);
        let fake = guarded_fake(&FLAG, CancelAt::Rewrite);
        let first = guarded_run(&fake, &mut history, Some(&email()), 1);
        assert!(first.is_err_and(|err| err.is::<Cancelled>()));

        // "Desfazer": the retry runs the same clip again, uncancelled.
        FLAG.store(false, Ordering::SeqCst);
        fake.cancel_at.set(CancelAt::Never);
        let second = guarded_run(&fake, &mut history, Some(&email()), 2);
        assert!(matches!(second, Ok(Outcome::Delivered(_))));
        assert_eq!(history.entries().len(), 1, "one entry for one speech");
        assert_eq!(
            *fake.before.borrow(),
            [Some("antes".to_string()), Some("antes".to_string())],
            "the retry reads what the person had copied, not the cancelled raw text"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn dictation_a_cancel_after_the_paste_was_sent_is_reported_as_pasted() {
        static FLAG: AtomicBool = AtomicBool::new(false);
        let dir = std::env::temp_dir().join(format!("eclume-sent-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let mut history = History::open(&dir, 20);
        let fake = guarded_fake(&FLAG, CancelAt::AfterPaste);
        let outcome = guarded_run(&fake, &mut history, None, 1);
        assert!(is_cancelled(&FLAG), "the cancel landed");
        assert!(matches!(&outcome, Ok(Outcome::Delivered(done)) if done.pasted));
        assert!(!cancelled_outcome(&outcome, true));
        let event = outcome_event(
            &outcome,
            true,
            false,
            PasteKey::ShiftInsert,
            false,
            Locale::En,
        );
        assert_eq!(event.kind, OutcomeKind::Pasted);
        assert_eq!(history.entries().len(), 1, "the delivered dictation stays");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn dictation_outcome_reports_a_delivery_as_such_whatever_the_cancel_flag() {
        let key = PasteKey::CtrlShiftV;
        let copied = outcome_event(
            &delivered(false, false),
            true,
            false,
            key,
            false,
            Locale::En,
        );
        assert_eq!(copied.kind, OutcomeKind::Copied);
        assert_eq!(copied.paste_key.as_deref(), Some("Ctrl+Shift+V"));
        let quiet = outcome_event(&Ok(Outcome::NoSpeech), true, false, key, false, Locale::En);
        assert_eq!(quiet.kind, OutcomeKind::Cancelled);
        assert!(cancelled_outcome(&Err(anyhow!("x")), true));
        assert!(!cancelled_outcome(&Err(anyhow!("x")), false));
    }

    fn clip(ms: u64) -> Clip {
        Clip {
            samples: vec![0.1; (ms * u64::from(wav::RATE) / 1000) as usize],
            ended: Ended::Released,
        }
    }

    #[test]
    fn dictation_a_cancel_right_after_a_retry_is_never_lost() {
        let dictation = Dictation::default();
        assert_eq!(dictation.begin_retry(0).unwrap_err(), NoRetry::NothingKept);
        locked(&dictation.kept).keep(clip(6_000), 2, 0);
        let kept = dictation.begin_retry(1).expect("a kept clip is retried");
        assert_eq!(kept.slot, 2);
        assert_eq!(locked(&dictation.inner).phase, Phase::Working);
        assert!(!is_cancelled(&dictation.cancelled));
        // The ✕ or the tray lands before the spawned thread starts sending the clip.
        dictation.request_cancel();
        dictation.begin_work();
        assert!(
            is_cancelled(&dictation.cancelled),
            "the cancel survives the move to Working, so the clip is not pasted"
        );
        assert_eq!(dictation.begin_retry(2).unwrap_err(), NoRetry::Busy);
    }

    #[test]
    fn dictation_a_cancel_after_the_capture_ended_stands() {
        let dictation = Dictation::default();
        {
            let mut inner = locked(&dictation.inner);
            inner.phase = Phase::Recording;
            inner.control = Some(Control::default());
        }
        // The capture returned `Released`; the ✕ lands before the move to Working.
        dictation.request_cancel();
        dictation.begin_work();
        assert!(
            is_cancelled(&dictation.cancelled),
            "the cancel survives the move to Working, so the clip is not pasted"
        );
        assert_eq!(locked(&dictation.inner).phase, Phase::Working);
        assert!(locked(&dictation.inner).control.is_none());
    }

    #[test]
    fn dictation_names_the_model_load_only_for_the_session_that_waits_for_it() {
        let dictation = Dictation::default();
        locked(&dictation.inner).phase = Phase::Recording;
        let model_loading = locked(&dictation.inner).model_loading.clone();
        dictation.begin_work();
        assert!(
            !dictation.name_model_load(&model_loading),
            "the server said nothing, or that the model is loaded"
        );
        model_loading.store(true, Ordering::SeqCst);
        assert!(dictation.name_model_load(&model_loading));
        assert_eq!(locked(&dictation.inner).stage, Some(Stage::LoadingModel));

        locked(&dictation.inner).stage = Some(Stage::Rewriting);
        assert!(
            !dictation.name_model_load(&model_loading),
            "the text is back"
        );

        // The next dictation is another session: a late answer or watcher does not touch it.
        *locked(&dictation.inner) = Inner {
            phase: Phase::Recording,
            ..Inner::default()
        };
        assert!(!dictation.name_model_load(&model_loading));
        dictation.begin_work();
        assert!(!dictation.name_model_load(&model_loading));
        assert_eq!(locked(&dictation.inner).stage, Some(Stage::Transcribing));
    }

    #[test]
    fn dictation_a_capture_moves_to_working_uncancelled() {
        let dictation = Dictation::default();
        {
            let mut inner = locked(&dictation.inner);
            inner.phase = Phase::Recording;
            inner.control = Some(Control::default());
        }
        dictation.cancelled.store(true, Ordering::SeqCst);
        dictation.begin_work();
        assert!(!is_cancelled(&dictation.cancelled));
        assert_eq!(locked(&dictation.inner).phase, Phase::Working);
    }
}
