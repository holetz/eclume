//! Where the credential lives: the device credential issued by sign-in or pairing, or the PAT
//! pasted in an earlier version; both are `eclp_` tokens and use the same entry in the OS keyring:
//! Secret Service on Linux (`secret_service.rs`), Credential Manager on Windows and Keychain on
//! macOS through the `keyring` crate. When the keyring refuses it (a session without Secret
//! Service, for example), in a `pat` file in the config directory with mode 0600, the same
//! protection as a `~/.netrc`, and the window warns the user. `ECLUME_PAT` overrides both for
//! development and tests.
//!
//! A keyring that cannot be read is an error ([`KeyringError`]), never "no credential", unless
//! nothing says there is one. What the app knows about its entry there ([`Entry`]) is in the
//! `pat-keyring` file, with no secret in it: after a sign-out, what is in the keyring is not used
//! again, and leaves when the keyring lets it.

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::{Mutex, MutexGuard, PoisonError, TryLockError};

use anyhow::{bail, Context, Result};
use serde::Serialize;

use crate::protocol::PAT_PREFIX;
#[cfg(all(feature = "os-keyring", target_os = "linux"))]
use crate::secret_service::{Bus, Vault};

/// Service and account of the keyring entry.
pub const KEYRING_SERVICE: &str = "eclume-desktop";
pub const KEYRING_ACCOUNT: &str = "pat";
/// Variable that overrides the stored PAT.
pub const PAT_ENV: &str = "ECLUME_PAT";
/// Fallback filename in the config directory.
pub const PAT_FILE: &str = "pat";
/// What is known about the keyring entry ([`Entry`]), next to [`PAT_FILE`].
const ENTRY_FILE: &str = "pat-keyring";

/// Where the PAT in use came from.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum PatSource {
    Env,
    Keyring,
    File,
}

/// Why the OS keyring did not do what was asked.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum KeyringProblem {
    /// Nobody provides a keyring in this session.
    NoService,
    /// It is locked: nobody was asked for the password, or the person refused.
    Locked,
    /// It is locked and lists no entry of ours. Some services list nothing while locked, so there
    /// may be one.
    LockedUnlisted,
    /// It failed, or stopped answering.
    Failed,
}

/// The OS keyring did not do what was asked. Says nothing about whether the credential exists.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct KeyringError {
    pub problem: KeyringProblem,
    detail: String,
}

impl KeyringError {
    pub fn new(problem: KeyringProblem, detail: impl std::fmt::Display) -> Self {
        Self {
            problem,
            detail: detail.to_string(),
        }
    }
}

impl std::fmt::Display for KeyringError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "OS keyring unavailable: {}", self.detail)
    }
}

impl std::error::Error for KeyringError {}

pub type KeyringResult<T> = std::result::Result<T, KeyringError>;

/// The keyring problem behind `err`, if that is what it is.
pub fn keyring_problem(err: &anyhow::Error) -> Option<KeyringProblem> {
    err.downcast_ref::<KeyringError>().map(|err| err.problem)
}

/// Whether reading a locked keyring may ask the person for its password.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Unlock {
    /// Background work: a locked keyring is [`KeyringProblem::Locked`].
    Never,
    /// A person is waiting for the answer.
    Ask,
}

/// A secret vault (the OS keyring, or a fake in tests). `set` comes from a person, so it may ask
/// for the password of a locked keyring.
pub trait SecretBackend: Send + Sync {
    /// The secret; `None` only when the vault says there is none.
    fn get(&self, unlock: Unlock) -> KeyringResult<Option<String>>;
    fn set(&self, secret: &str) -> KeyringResult<()>;
    fn delete(&self, unlock: Unlock) -> KeyringResult<()>;
    /// Whether it may ever hold a secret.
    fn stores(&self) -> bool {
        true
    }
}

/// The OS keyring.
#[cfg(feature = "os-keyring")]
pub struct OsKeyring;

/// One for the process: what a person approved lasts as long as its connection.
#[cfg(all(feature = "os-keyring", target_os = "linux"))]
static VAULT: Vault<Bus> = Vault::new(Bus);

/// Runs `op` on its own thread. The Secret Service client uses `block_on` internally and panics
/// on a thread already running a Tokio runtime (a Tauri `async` command, the updater). On a thread
/// without a runtime, `block_on` works, and any remaining panic becomes an error.
#[cfg(feature = "os-keyring")]
fn isolated<T: Send>(op: impl FnOnce() -> KeyringResult<T> + Send) -> KeyringResult<T> {
    let failed = |detail: String| KeyringError::new(KeyringProblem::Failed, detail);
    std::thread::scope(|scope| {
        std::thread::Builder::new()
            .name("eclume-keyring".into())
            .spawn_scoped(scope, op)
            .map_err(|err| failed(format!("no thread for it: {err}")))?
            .join()
            .unwrap_or_else(|_| Err(failed("panic".into())))
    })
}

#[cfg(all(feature = "os-keyring", target_os = "linux"))]
impl SecretBackend for OsKeyring {
    fn get(&self, unlock: Unlock) -> KeyringResult<Option<String>> {
        isolated(|| VAULT.get(unlock))
    }

    fn set(&self, secret: &str) -> KeyringResult<()> {
        isolated(|| VAULT.set(secret))
    }

    fn delete(&self, unlock: Unlock) -> KeyringResult<()> {
        isolated(|| VAULT.delete(unlock))
    }
}

#[cfg(all(feature = "os-keyring", not(target_os = "linux")))]
impl OsKeyring {
    fn entry() -> KeyringResult<keyring::Entry> {
        keyring::Entry::new(KEYRING_SERVICE, KEYRING_ACCOUNT).map_err(Self::failed)
    }

    fn failed(err: keyring::Error) -> KeyringError {
        KeyringError::new(KeyringProblem::Failed, err)
    }
}

/// Windows and macOS decide by themselves when to ask the person.
#[cfg(all(feature = "os-keyring", not(target_os = "linux")))]
impl SecretBackend for OsKeyring {
    fn get(&self, _unlock: Unlock) -> KeyringResult<Option<String>> {
        isolated(|| match Self::entry()?.get_password() {
            Ok(secret) => Ok(Some(secret)),
            Err(keyring::Error::NoEntry) => Ok(None),
            Err(err) => Err(Self::failed(err)),
        })
    }

    fn set(&self, secret: &str) -> KeyringResult<()> {
        isolated(|| Self::entry()?.set_password(secret).map_err(Self::failed))
    }

    fn delete(&self, _unlock: Unlock) -> KeyringResult<()> {
        isolated(|| match Self::entry()?.delete_credential() {
            Ok(()) | Err(keyring::Error::NoEntry) => Ok(()),
            Err(err) => Err(Self::failed(err)),
        })
    }
}

/// Without a keyring (built without `os-keyring`): nothing stored here, and `PatStore` uses the
/// file.
pub struct NoKeyring;

impl SecretBackend for NoKeyring {
    fn get(&self, _unlock: Unlock) -> KeyringResult<Option<String>> {
        Ok(None)
    }

    fn set(&self, _secret: &str) -> KeyringResult<()> {
        Err(KeyringError::new(
            KeyringProblem::NoService,
            "no keyring in this build",
        ))
    }

    fn delete(&self, _unlock: Unlock) -> KeyringResult<()> {
        Ok(())
    }

    fn stores(&self) -> bool {
        false
    }
}

/// What the app knows about its entry in the keyring, for when the keyring cannot be asked.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Entry {
    /// No note, as after an update from a version that kept none: what is there is used.
    Unknown,
    /// The credential in use was there.
    Stored,
    /// What is there was replaced or signed out: never used, and deleted when the keyring lets it.
    /// Lasts until the next credential stored there, because a keyring may say it has nothing to
    /// delete and list the entry later.
    LeftOver,
}

impl Entry {
    const NOTED: [(Self, &'static str); 2] =
        [(Self::Stored, "stored"), (Self::LeftOver, "left-over")];
}

/// Reads, writes and deletes the PAT.
pub struct PatStore {
    file: PathBuf,
    /// Held while the keyring entry changes, so that deleting a left-over entry never deletes the
    /// one a sign-in has just stored.
    changing: Mutex<()>,
    /// Reads since the entry was left over ([`Self::delete_left_over`]).
    left_over_reads: AtomicU32,
    /// Whether the log already says that the note cannot be read.
    warned_of_note: AtomicBool,
    keyring: Box<dyn SecretBackend>,
    env: Option<String>,
}

impl PatStore {
    /// The real vault: OS keyring (with `os-keyring`), file in `config_dir` and the `ECLUME_PAT`
    /// variable.
    pub fn new(config_dir: &Path) -> Self {
        #[cfg(feature = "os-keyring")]
        let keyring: Box<dyn SecretBackend> = Box::new(OsKeyring);
        #[cfg(not(feature = "os-keyring"))]
        let keyring: Box<dyn SecretBackend> = Box::new(NoKeyring);
        Self::with_backend(
            config_dir.join(PAT_FILE),
            keyring,
            std::env::var(PAT_ENV).ok(),
        )
    }

    pub fn with_backend(
        file: PathBuf,
        keyring: Box<dyn SecretBackend>,
        env: Option<String>,
    ) -> Self {
        Self {
            file,
            changing: Mutex::new(()),
            left_over_reads: AtomicU32::new(0),
            warned_of_note: AtomicBool::new(false),
            keyring,
            env: env.filter(|pat| !pat.trim().is_empty()),
        }
    }

    /// The PAT in use and where it came from; `None` when there is none. A keyring that cannot be
    /// read is a [`KeyringError`]; a locked one is not unlocked, so this never opens a prompt.
    pub fn load(&self) -> Result<Option<(String, PatSource)>> {
        self.read(Unlock::Never)
    }

    /// [`Self::load`] for an app that knows whether somebody is `signed_in`. With no sign of a
    /// credential (nobody signed in, none noted, none listed by the keyring), a keyring that cannot
    /// be read is `None`, and its password is not asked for: there is nothing to unlock. Otherwise
    /// [`Unlock::Ask`] may ask for it.
    pub fn load_for(&self, unlock: Unlock, signed_in: bool) -> Result<Option<(String, PatSource)>> {
        let read = self.load();
        let Some(problem) = read.as_ref().err().and_then(keyring_problem) else {
            return read;
        };
        let expected = signed_in || problem == KeyringProblem::Locked || self.noted(Entry::Stored);
        match problem {
            _ if !expected => Ok(None),
            KeyringProblem::Locked | KeyringProblem::LockedUnlisted if unlock == Unlock::Ask => {
                self.read(Unlock::Ask)
            }
            _ => read,
        }
    }

    /// [`Self::load_for`] for the running app, the one process that keeps the note about the
    /// keyring entry: first deletes a left-over one, if the keyring lets it without a prompt.
    pub fn refresh(&self, unlock: Unlock, signed_in: bool) -> Result<Option<(String, PatSource)>> {
        self.delete_left_over();
        let read = self.load_for(unlock, signed_in);
        if let Ok(read) = &read {
            if let Err(err) = self.note_read(read.as_ref().map(|(_, source)| *source)) {
                log::warn!("{err:#}");
            }
        }
        read
    }

    /// The file is read before the keyring: [`Self::save`] writes it only when the keyring refused
    /// the credential and deletes it otherwise, so a PAT in it is the one in use.
    fn read(&self, unlock: Unlock) -> Result<Option<(String, PatSource)>> {
        if let Some(pat) = &self.env {
            return Ok(Some((pat.trim().to_string(), PatSource::Env)));
        }
        if let Some(pat) = self.read_file()? {
            return Ok(Some((pat, PatSource::File)));
        }
        let entry = self.entry();
        match &entry {
            // Once, not at every read of the loops.
            Err(err) if !self.warned_of_note.swap(true, Ordering::Relaxed) => {
                log::warn!("the keyring entry is taken for left over: {err:#}");
            }
            Err(_) => {}
            Ok(_) => self.warned_of_note.store(false, Ordering::Relaxed),
        }
        if !matches!(entry, Ok(Entry::Unknown | Entry::Stored)) {
            return Ok(None);
        }
        let stored = self.keyring.get(unlock)?;
        Ok(stored.map(|pat| (pat, PatSource::Keyring)))
    }

    /// Whether the keyring entry is not used because the note about it cannot be read.
    pub fn unreadable_note(&self) -> bool {
        self.env.is_none() && matches!(self.read_file(), Ok(None)) && self.entry().is_err()
    }

    /// Waits for whoever is changing the entry. Nothing is left half done by a panic: the note is
    /// written whole.
    fn change(&self) -> MutexGuard<'_, ()> {
        self.changing.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// [`Self::change`] for a read, which never waits for a person at a prompt.
    fn change_now(&self) -> Option<MutexGuard<'_, ()>> {
        match self.changing.try_lock() {
            Ok(change) => Some(change),
            Err(TryLockError::Poisoned(poisoned)) => Some(poisoned.into_inner()),
            Err(TryLockError::WouldBlock) => None,
        }
    }

    /// Deletes a left-over entry, if the keyring lets it without a prompt: at the first read, the
    /// second, the fourth, and so on. It is not used anyway, and each access may bother the person
    /// (KeePassXC may ask for its database to be unlocked).
    fn delete_left_over(&self) {
        if !self.noted(Entry::LeftOver) {
            return;
        }
        // A sign-in or sign-out under way settles it by itself.
        let Some(_change) = self.change_now() else {
            return;
        };
        if !self.noted(Entry::LeftOver) {
            return;
        }
        let read = self.left_over_reads.fetch_add(1, Ordering::Relaxed) + 1;
        if read.is_power_of_two() {
            if let Err(err) = self.keyring.delete(Unlock::Never) {
                log::debug!("{err}; the entry is still left over");
            }
        }
    }

    /// Notes what a read said, never over a left-over entry.
    fn note_read(&self, source: Option<PatSource>) -> Result<()> {
        let next = |entry| match (source, entry) {
            (Some(PatSource::Keyring), Entry::Unknown) => Some(Entry::Stored),
            // An earlier version kept no note of what it left in the keyring.
            (Some(PatSource::File), Entry::Unknown) => Some(Entry::LeftOver),
            (None, Entry::Stored) => Some(Entry::Unknown),
            _ => None,
        };
        let next = || self.entry().ok().and_then(next);
        if next().is_none() {
            return Ok(());
        }
        let Some(_change) = self.change_now() else {
            return Ok(());
        };
        next().map_or(Ok(()), |entry| self.note(entry))
    }

    fn entry_file(&self) -> PathBuf {
        self.file.with_file_name(ENTRY_FILE)
    }

    /// What the note says. One that cannot be read may have said that the entry is left over, so
    /// the entry is not used until the next credential is stored.
    fn entry(&self) -> Result<Entry> {
        let file = self.entry_file();
        match std::fs::read_to_string(&file) {
            Ok(noted) => Entry::NOTED
                .iter()
                .find(|(_, name)| *name == noted.trim())
                .map(|(entry, _)| *entry)
                .with_context(|| format!("{} says nothing known", file.display())),
            Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(Entry::Unknown),
            Err(err) => Err(err).with_context(|| format!("falha ao ler {}", file.display())),
        }
    }

    fn noted(&self, entry: Entry) -> bool {
        self.entry().is_ok_and(|noted| noted == entry)
    }

    /// Writes the note whole or not at all.
    fn note(&self, entry: Entry) -> Result<()> {
        if !self.keyring.stores() || self.noted(entry) {
            return Ok(());
        }
        let file = self.entry_file();
        let Some((_, name)) = Entry::NOTED.iter().find(|(noted, _)| *noted == entry) else {
            return remove(&file);
        };
        let new = file.with_extension("new");
        write_private(&new, name)?;
        std::fs::rename(&new, &file).with_context(|| format!("falha ao gravar {}", file.display()))
    }

    fn read_file(&self) -> Result<Option<String>> {
        match std::fs::read_to_string(&self.file) {
            Ok(pat) => Ok(Some(pat.trim().to_string()).filter(|pat| !pat.is_empty())),
            Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(None),
            Err(err) => Err(err).with_context(|| format!("falha ao ler {}", self.file.display())),
        }
    }

    /// Stores the PAT in the keyring; without a keyring, in the 0600 file. Returns where it was
    /// stored.
    pub fn save(&self, pat: &str) -> Result<PatSource> {
        let pat = pat.trim();
        if !pat.starts_with(PAT_PREFIX) || pat.len() <= PAT_PREFIX.len() {
            bail!("PAT inválido: um PAT do eclume começa com {PAT_PREFIX}");
        }
        let _change = self.change();
        match self.keyring.set(pat) {
            Ok(()) => {
                if let Err(err) = self.note(Entry::Stored) {
                    if !matches!(self.entry(), Ok(Entry::Unknown | Entry::Stored)) {
                        // What is in the keyring would not be used.
                        return self.save_in_file(pat, &err);
                    }
                    log::warn!("{err:#}");
                }
                remove(&self.file)?;
                Ok(PatSource::Keyring)
            }
            Err(err) => self.save_in_file(pat, &err.into()),
        }
    }

    fn save_in_file(&self, pat: &str, why: &anyhow::Error) -> Result<PatSource> {
        log::warn!("{why:#}; storing the PAT in {}", self.file.display());
        write_private(&self.file, pat)?;
        // The file is read first, so a note that fails here brings nothing back.
        if let Err(err) = self.leave(Unlock::Never) {
            log::warn!("{err:#}");
        }
        Ok(PatSource::File)
    }

    /// Forgets the stored PAT (keyring and file), for a person who is waiting.
    pub fn clear(&self) -> Result<()> {
        self.clear_for(Unlock::Ask)
    }

    /// Forgets the stored PAT. What the keyring does not delete is left over: it is not used
    /// again, and [`Self::refresh`] deletes it when the keyring lets it.
    pub fn clear_for(&self, unlock: Unlock) -> Result<()> {
        let _change = self.change();
        self.leave(unlock)?;
        remove(&self.file)
    }

    /// Nobody is signed in, by a sign-out: an entry an earlier version kept no note of is left
    /// over.
    pub fn signed_out_before(&self) -> Result<()> {
        let _change = self.change();
        if self.noted(Entry::Unknown) {
            self.note(Entry::LeftOver)?;
        }
        Ok(())
    }

    /// Stops using the entry of the keyring, and deletes it if the keyring lets it. The note comes
    /// first, so the app closing in between brings nothing back; without it, only the deletion is
    /// left to trust.
    fn leave(&self, unlock: Unlock) -> Result<()> {
        self.left_over_reads.store(0, Ordering::Relaxed);
        let noted = self.note(Entry::LeftOver);
        match self.keyring.delete(unlock) {
            Ok(()) => {
                if let Err(err) = noted {
                    log::warn!("{err:#}");
                }
                Ok(())
            }
            Err(err) => {
                log::warn!("{err}; the entry will be deleted when the keyring answers");
                noted
            }
        }
    }
}

fn remove(file: &Path) -> Result<()> {
    match std::fs::remove_file(file) {
        Ok(()) => Ok(()),
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(err) => Err(err).with_context(|| format!("falha ao apagar {}", file.display())),
    }
}

/// Writes a file readable only by its owner (0600 on Unix; on Windows, the user's config directory
/// is already restricted to them).
fn write_private(path: &Path, content: &str) -> Result<()> {
    use std::io::Write;

    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)
            .with_context(|| format!("falha ao criar {}", dir.display()))?;
    }
    let mut options = std::fs::OpenOptions::new();
    options.write(true).create(true).truncate(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
        options.mode(0o600);
        // An existing file keeps its old mode on `open`: fix it before writing.
        if path.exists() {
            std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o600))?;
        }
    }
    let mut file = options
        .open(path)
        .with_context(|| format!("falha ao gravar {}", path.display()))?;
    file.write_all(content.as_bytes())?;
    file.sync_all()?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use std::sync::{Arc, Mutex};

    use super::*;

    /// In-memory keyring; with a `problem`, it refuses everything.
    #[derive(Clone, Default)]
    struct FakeKeyring {
        secret: Arc<Mutex<Option<String>>>,
        problem: Arc<Mutex<Option<KeyringProblem>>>,
        /// Answers that it holds nothing, as KeePassXC does with its database closed.
        closed: Arc<Mutex<bool>>,
        /// How many times it was asked to delete.
        deletions: Arc<Mutex<u32>>,
    }

    impl FakeKeyring {
        fn refusing(problem: KeyringProblem) -> Self {
            let keyring = Self::default();
            keyring.set_problem(Some(problem));
            keyring
        }

        fn set_problem(&self, problem: Option<KeyringProblem>) {
            *self.problem.lock().unwrap() = problem;
        }

        fn close(&self, closed: bool) {
            *self.closed.lock().unwrap() = closed;
        }

        fn answer(&self) -> KeyringResult<std::sync::MutexGuard<'_, Option<String>>> {
            match *self.problem.lock().unwrap() {
                Some(problem) => Err(KeyringError::new(problem, "fake")),
                None => Ok(self.secret.lock().unwrap()),
            }
        }
    }

    impl SecretBackend for FakeKeyring {
        fn get(&self, _unlock: Unlock) -> KeyringResult<Option<String>> {
            let secret = self.answer()?.clone();
            Ok(secret.filter(|_| !*self.closed.lock().unwrap()))
        }
        fn set(&self, secret: &str) -> KeyringResult<()> {
            if *self.closed.lock().unwrap() {
                return Err(KeyringError::new(KeyringProblem::Failed, "closed"));
            }
            *self.answer()? = Some(secret.to_string());
            Ok(())
        }
        fn delete(&self, _unlock: Unlock) -> KeyringResult<()> {
            *self.deletions.lock().unwrap() += 1;
            let mut secret = self.answer()?;
            if !*self.closed.lock().unwrap() {
                *secret = None;
            }
            Ok(())
        }
    }

    const PROBLEMS: [KeyringProblem; 4] = [
        KeyringProblem::NoService,
        KeyringProblem::Locked,
        KeyringProblem::LockedUnlisted,
        KeyringProblem::Failed,
    ];

    fn dir(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("eclume-pat-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        dir
    }

    #[test]
    fn stores_in_keyring_and_reads_back() {
        let dir = dir("chaveiro");
        let keyring = FakeKeyring::default();
        let store = PatStore::with_backend(dir.join(PAT_FILE), Box::new(keyring.clone()), None);
        assert_eq!(store.load().unwrap(), None);
        assert_eq!(store.save(" eclp_abc\n").unwrap(), PatSource::Keyring);
        assert_eq!(keyring.secret.lock().unwrap().as_deref(), Some("eclp_abc"));
        assert_eq!(
            store.load().unwrap(),
            Some(("eclp_abc".into(), PatSource::Keyring))
        );
        assert!(!dir.join(PAT_FILE).exists());
        store.clear().unwrap();
        assert_eq!(store.load().unwrap(), None);
    }

    #[test]
    fn without_keyring_falls_back_to_private_file() {
        let dir = dir("arquivo");
        let broken = FakeKeyring::refusing(KeyringProblem::NoService);
        let store = PatStore::with_backend(dir.join(PAT_FILE), Box::new(broken), None);
        assert_eq!(store.save("eclp_xyz").unwrap(), PatSource::File);
        assert_eq!(
            store.load().unwrap(),
            Some(("eclp_xyz".into(), PatSource::File))
        );
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = std::fs::metadata(dir.join(PAT_FILE))
                .unwrap()
                .permissions()
                .mode();
            assert_eq!(mode & 0o777, 0o600);
        }
        store.clear().unwrap();
        assert!(!dir.join(PAT_FILE).exists());
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn a_keyring_that_cannot_be_read_is_not_a_missing_credential() {
        let dir = dir("ilegivel");
        let keyring = FakeKeyring::default();
        let store = PatStore::with_backend(dir.join(PAT_FILE), Box::new(keyring.clone()), None);
        store.save("eclp_abc").unwrap();
        for problem in PROBLEMS {
            keyring.set_problem(Some(problem));
            let err = store.load().unwrap_err();
            assert_eq!(keyring_problem(&err), Some(problem));
            let err = store.load_for(Unlock::Ask, true).unwrap_err();
            assert_eq!(keyring_problem(&err), Some(problem));
        }
        assert!(!dir.join(PAT_FILE).exists());
        // The keyring is back: the same credential, with nothing to do.
        keyring.set_problem(None);
        assert_eq!(
            store.load().unwrap(),
            Some(("eclp_abc".into(), PatSource::Keyring))
        );
    }

    #[test]
    fn a_credential_the_keyring_did_not_delete_is_never_used_again() {
        for problem in PROBLEMS {
            let dir = dir("sobra");
            let keyring = FakeKeyring::default();
            let open =
                || PatStore::with_backend(dir.join(PAT_FILE), Box::new(keyring.clone()), None);
            let store = open();
            store.save("eclp_a").unwrap();
            keyring.set_problem(Some(problem));
            // Another account signs in, and out, with the keyring still out.
            assert_eq!(store.save("eclp_b").unwrap(), PatSource::File);
            store.clear().unwrap();
            assert!(!dir.join(PAT_FILE).exists());
            assert_eq!(store.load().unwrap(), None);

            keyring.set_problem(None);
            assert_eq!(keyring.secret.lock().unwrap().as_deref(), Some("eclp_a"));
            assert_eq!(store.load().unwrap(), None);
            assert_eq!(open().load().unwrap(), None);
            // The next sign-in takes its place.
            assert_eq!(store.save("eclp_c").unwrap(), PatSource::Keyring);
            let stored = Some(("eclp_c".to_string(), PatSource::Keyring));
            assert_eq!(store.load().unwrap(), stored);
            assert_eq!(open().load().unwrap(), stored);
            std::fs::remove_dir_all(dir).unwrap();
        }
    }

    #[test]
    fn a_keyring_that_says_it_holds_nothing_does_not_bring_the_credential_back() {
        for replaced in [false, true] {
            let dir = dir("fechado");
            let keyring = FakeKeyring::default();
            let open =
                || PatStore::with_backend(dir.join(PAT_FILE), Box::new(keyring.clone()), None);
            // As an earlier version left it: no note.
            *keyring.secret.lock().unwrap() = Some("eclp_a".into());
            keyring.close(true);
            let store = open();
            if replaced {
                assert_eq!(store.save("eclp_b").unwrap(), PatSource::File);
            }
            store.clear().unwrap();
            assert_eq!(store.refresh(Unlock::Never, false).unwrap(), None);
            assert_eq!(keyring.secret.lock().unwrap().as_deref(), Some("eclp_a"));

            keyring.close(false);
            assert_eq!(open().load().unwrap(), None);
            assert_eq!(open().refresh(Unlock::Ask, false).unwrap(), None);
            assert_eq!(*keyring.secret.lock().unwrap(), None);
            // Signing in again is not taken for the old one.
            assert_eq!(store.save("eclp_c").unwrap(), PatSource::Keyring);
            let stored = Some(("eclp_c".to_string(), PatSource::Keyring));
            assert_eq!(open().refresh(Unlock::Never, true).unwrap(), stored);
            assert_eq!(open().refresh(Unlock::Never, true).unwrap(), stored);
            std::fs::remove_dir_all(dir).unwrap();
        }
    }

    #[test]
    fn a_left_over_entry_is_not_deleted_again_at_every_read() {
        for problem in [None, Some(KeyringProblem::Locked)] {
            let dir = dir("sobra-espaco");
            let keyring = FakeKeyring::default();
            let store = PatStore::with_backend(dir.join(PAT_FILE), Box::new(keyring.clone()), None);
            store.save("eclp_a").unwrap();
            keyring.set_problem(problem);
            store.clear().unwrap();
            for _ in 0..1000 {
                assert_eq!(store.refresh(Unlock::Never, false).unwrap(), None);
            }
            let deletions = *keyring.deletions.lock().unwrap();
            assert!((2..=12).contains(&deletions), "{deletions}");
            std::fs::remove_dir_all(dir).unwrap();
        }
    }

    /// Spoils the note in each way it cannot be read.
    fn spoil(note: &Path, way: usize) {
        let _ = std::fs::remove_file(note);
        match way {
            0 => std::fs::write(note, [0xff, 0xfe]).unwrap(),
            1 => std::fs::write(note, "left-ov").unwrap(),
            2 => std::fs::create_dir_all(note.join("x")).unwrap(),
            _ => {
                std::fs::write(note, "left-over").unwrap();
                #[cfg(unix)]
                {
                    use std::os::unix::fs::PermissionsExt;
                    std::fs::set_permissions(note, std::fs::Permissions::from_mode(0o000)).unwrap();
                }
            }
        }
    }

    #[test]
    fn a_note_that_cannot_be_read_blocks_no_sign_in_and_revives_nobody() {
        for way in 0..4 {
            for problem in [None, Some(KeyringProblem::Failed)] {
                let dir = dir("nota-ruim");
                let keyring = FakeKeyring::default();
                let open =
                    || PatStore::with_backend(dir.join(PAT_FILE), Box::new(keyring.clone()), None);
                let store = open();
                store.save("eclp_a").unwrap();
                keyring.set_problem(Some(KeyringProblem::Failed));
                store.clear().unwrap();
                spoil(&dir.join(ENTRY_FILE), way);
                // What it said is not known, so what the keyring still has is not used.
                keyring.set_problem(None);
                assert_eq!(store.load().unwrap(), None, "{way}");
                assert_eq!(open().refresh(Unlock::Ask, false).unwrap(), None);

                keyring.set_problem(problem);
                let source = store.save("eclp_b").unwrap();
                let stored = Some(("eclp_b".to_string(), source));
                keyring.set_problem(None);
                for _ in 0..3 {
                    assert_eq!(store.refresh(Unlock::Never, true).unwrap(), stored, "{way}");
                    assert_eq!(open().refresh(Unlock::Never, true).unwrap(), stored);
                }
                store.clear().unwrap();
                assert_eq!(open().refresh(Unlock::Never, false).unwrap(), None);
                std::fs::remove_dir_all(dir).unwrap();
            }
        }
    }

    #[test]
    fn without_a_keyring_in_the_build_nothing_is_noted() {
        let dir = dir("sem-nota");
        let store = PatStore::with_backend(dir.join(PAT_FILE), Box::new(NoKeyring), None);
        store.save("eclp_a").unwrap();
        assert!(store.refresh(Unlock::Never, true).unwrap().is_some());
        store.clear().unwrap();
        assert!(!dir.join(ENTRY_FILE).exists());
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn a_keyring_out_with_no_sign_of_a_credential_is_no_credential() {
        let dir = dir("sem-sinal");
        let keyring = FakeKeyring::default();
        let store = PatStore::with_backend(dir.join(PAT_FILE), Box::new(keyring.clone()), None);
        for problem in PROBLEMS {
            keyring.set_problem(Some(problem));
            // Locked with the entry listed says by itself that there is one.
            let listed = problem == KeyringProblem::Locked;
            assert_eq!(store.load_for(Unlock::Ask, false).is_err(), listed);
            assert!(store.load_for(Unlock::Ask, true).is_err());
        }
        // Read once, it is remembered without an account.
        keyring.set_problem(None);
        *keyring.secret.lock().unwrap() = Some("eclp_antigo".into());
        assert!(store.refresh(Unlock::Never, false).unwrap().is_some());
        for problem in PROBLEMS {
            keyring.set_problem(Some(problem));
            assert!(store.load_for(Unlock::Never, false).is_err());
        }
        // The note says nothing else.
        let note = std::fs::read_to_string(dir.join(ENTRY_FILE)).unwrap();
        assert_eq!(note, "stored");
        store.clear().unwrap();
        assert_eq!(store.load_for(Unlock::Ask, false).unwrap(), None);
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn a_left_over_entry_leaves_when_the_keyring_answers_and_never_the_new_one() {
        let dir = dir("sobra-sai");
        let keyring = FakeKeyring::default();
        let store = PatStore::with_backend(dir.join(PAT_FILE), Box::new(keyring.clone()), None);
        store.save("eclp_a").unwrap();
        keyring.set_problem(Some(KeyringProblem::Failed));
        store.clear().unwrap();
        assert_eq!(store.refresh(Unlock::Never, false).unwrap(), None);
        keyring.set_problem(None);
        {
            // While a sign-in is under way, the entry is the sign-in's.
            let _signing_in = store.change();
            assert_eq!(store.refresh(Unlock::Never, false).unwrap(), None);
            assert!(keyring.secret.lock().unwrap().is_some());
        }
        assert_eq!(store.refresh(Unlock::Never, false).unwrap(), None);
        assert_eq!(*keyring.secret.lock().unwrap(), None);
        store.save("eclp_b").unwrap();
        for _ in 0..3 {
            let read = store.refresh(Unlock::Never, true).unwrap();
            assert_eq!(read, Some(("eclp_b".into(), PatSource::Keyring)));
        }
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn the_file_wins_over_an_older_credential_in_the_keyring() {
        let dir = dir("arquivo-vence");
        let keyring = FakeKeyring::default();
        let store = PatStore::with_backend(dir.join(PAT_FILE), Box::new(keyring.clone()), None);
        store.save("eclp_velho").unwrap();
        // A new sign-in while the keyring was out went to the file.
        keyring.set_problem(Some(KeyringProblem::Failed));
        assert_eq!(store.save("eclp_novo").unwrap(), PatSource::File);
        keyring.set_problem(None);
        assert_eq!(
            store.load().unwrap(),
            Some(("eclp_novo".into(), PatSource::File))
        );
        store.clear().unwrap();
        assert_eq!(store.load().unwrap(), None);
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn returning_keyring_clears_file() {
        let dir = dir("migra");
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join(PAT_FILE), "eclp_velho").unwrap();
        let store =
            PatStore::with_backend(dir.join(PAT_FILE), Box::new(FakeKeyring::default()), None);
        assert_eq!(
            store.load().unwrap(),
            Some(("eclp_velho".into(), PatSource::File))
        );
        store.save("eclp_novo").unwrap();
        assert!(!dir.join(PAT_FILE).exists());
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn environment_variable_overrides_and_invalid_pat_is_rejected() {
        let store = PatStore::with_backend(
            dir("env").join(PAT_FILE),
            Box::new(FakeKeyring::default()),
            Some("eclp_env".into()),
        );
        assert_eq!(
            store.load().unwrap(),
            Some(("eclp_env".into(), PatSource::Env))
        );
        assert!(store.save("ghp_token").is_err());
        assert!(store.save("eclp_").is_err());
    }

    #[cfg(feature = "os-keyring")]
    #[test]
    fn keyring_runs_on_own_thread_and_panic_becomes_error() {
        // Outside the caller's thread, the Secret Service's `block_on` does not see its runtime.
        let name = isolated(|| Ok(std::thread::current().name().map(str::to_owned))).unwrap();
        assert_eq!(name.as_deref(), Some("eclume-keyring"));
        let err = isolated::<()>(|| panic!("poisoned vault")).unwrap_err();
        assert_eq!(err.problem, KeyringProblem::Failed);
        assert_eq!(err.to_string(), "OS keyring unavailable: panic");
    }
}
