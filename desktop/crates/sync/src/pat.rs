//! Where the credential lives: the device credential issued by sign-in or pairing, or the PAT
//! pasted in an earlier version; both are `eclp_` tokens and use the same entry in the OS keyring:
//! Secret Service on Linux (`secret_service.rs`), Credential Manager on Windows and Keychain on
//! macOS through the `keyring` crate. When the keyring refuses it (a session without Secret
//! Service, for example), in a `pat` file in the config directory with mode 0600, the same
//! protection as a `~/.netrc`, and the window warns the user. `ECLUME_PAT` overrides both for
//! development and tests.
//!
//! A keyring that cannot be read is an error ([`KeyringError`]), never "no credential".

use std::path::{Path, PathBuf};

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

/// A secret vault (the OS keyring, or a fake in tests). `set` and `delete` come from a person, so
/// they may ask for the password of a locked keyring.
pub trait SecretBackend: Send + Sync {
    /// The secret; `None` only when the vault says there is none.
    fn get(&self, unlock: Unlock) -> KeyringResult<Option<String>>;
    fn set(&self, secret: &str) -> KeyringResult<()>;
    fn delete(&self) -> KeyringResult<()>;
}

/// The OS keyring.
#[cfg(feature = "os-keyring")]
pub struct OsKeyring;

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
        isolated(|| Vault::new(Bus).get(unlock))
    }

    fn set(&self, secret: &str) -> KeyringResult<()> {
        isolated(|| Vault::new(Bus).set(secret))
    }

    fn delete(&self) -> KeyringResult<()> {
        isolated(|| Vault::new(Bus).delete())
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

    fn delete(&self) -> KeyringResult<()> {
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

    fn delete(&self) -> KeyringResult<()> {
        Ok(())
    }
}

/// Reads, writes and deletes the PAT.
pub struct PatStore {
    file: PathBuf,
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
            keyring,
            env: env.filter(|pat| !pat.trim().is_empty()),
        }
    }

    /// The PAT in use and where it came from; `None` when there is none. A keyring that cannot be
    /// read is a [`KeyringError`]; a locked one is not unlocked, so this never opens a prompt.
    pub fn load(&self) -> Result<Option<(String, PatSource)>> {
        self.load_for(Unlock::Never)
    }

    /// [`Self::load`] when a person is waiting: a locked keyring may ask for its password.
    pub fn load_asking(&self) -> Result<Option<(String, PatSource)>> {
        self.load_for(Unlock::Ask)
    }

    /// [`Self::load`] or [`Self::load_asking`], by `unlock`. The file is read before the keyring:
    /// [`Self::save`] writes it only when the keyring refused the credential and deletes it
    /// otherwise, so a PAT in it is the one in use.
    pub fn load_for(&self, unlock: Unlock) -> Result<Option<(String, PatSource)>> {
        if let Some(pat) = &self.env {
            return Ok(Some((pat.trim().to_string(), PatSource::Env)));
        }
        if let Some(pat) = self.read_file()? {
            return Ok(Some((pat, PatSource::File)));
        }
        let stored = self.keyring.get(unlock)?;
        Ok(stored.map(|pat| (pat, PatSource::Keyring)))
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
        match self.keyring.set(pat) {
            Ok(()) => {
                self.remove_file()?;
                Ok(PatSource::Keyring)
            }
            Err(err) => {
                log::warn!("{err}; storing the PAT in {}", self.file.display());
                write_private(&self.file, pat)?;
                Ok(PatSource::File)
            }
        }
    }

    /// Forgets the stored PAT (keyring and file). A keyring that refuses is an error, and nothing
    /// is deleted, unless the PAT in use is the file's.
    pub fn clear(&self) -> Result<()> {
        if let Err(err) = self.keyring.delete() {
            if self.read_file()?.is_none() {
                return Err(err.into());
            }
            log::warn!("{err}");
        }
        self.remove_file()
    }

    fn remove_file(&self) -> Result<()> {
        match std::fs::remove_file(&self.file) {
            Ok(()) => Ok(()),
            Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(()),
            Err(err) => {
                Err(err).with_context(|| format!("falha ao apagar {}", self.file.display()))
            }
        }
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

        fn answer(&self) -> KeyringResult<std::sync::MutexGuard<'_, Option<String>>> {
            match *self.problem.lock().unwrap() {
                Some(problem) => Err(KeyringError::new(problem, "fake")),
                None => Ok(self.secret.lock().unwrap()),
            }
        }
    }

    impl SecretBackend for FakeKeyring {
        fn get(&self, _unlock: Unlock) -> KeyringResult<Option<String>> {
            Ok(self.answer()?.clone())
        }
        fn set(&self, secret: &str) -> KeyringResult<()> {
            *self.answer()? = Some(secret.to_string());
            Ok(())
        }
        fn delete(&self) -> KeyringResult<()> {
            *self.answer()? = None;
            Ok(())
        }
    }

    const PROBLEMS: [KeyringProblem; 3] = [
        KeyringProblem::NoService,
        KeyringProblem::Locked,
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
            let err = store.load_asking().unwrap_err();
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
