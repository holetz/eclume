//! The OS keyring on Linux: one entry in the Secret Service, the same one the `keyring` crate wrote
//! (attributes, label and content type), so a credential stored by an earlier version is found.
//!
//! One connection is kept while it works, and replaced when an access over it fails. Kept, because
//! KeePassXC ties the person's approval of an entry to the connection: on a new one, the entry is
//! locked again. Replaced, because a session belongs to the daemon that opened it: `keyring` keeps
//! one for the whole process, and after the daemon restarts every read answers `NoSession`.

use std::collections::HashMap;
use std::io::ErrorKind;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};

use ::secret_service::blocking::{Item, SecretService};
use ::secret_service::{EncryptionType, Error};
use zbus::blocking::Connection;
use zbus::zvariant::OwnedObjectPath;

use crate::pat::{
    KeyringError, KeyringProblem, KeyringResult, SecretBackend, Unlock, KEYRING_ACCOUNT,
    KEYRING_SERVICE,
};

const CONTENT_TYPE: &str = "application/octet-stream";
const SERVICE: &str = "org.freedesktop.secrets";
const ITEM_INTERFACE: &str = "org.freedesktop.Secret.Item";
/// The prompt path of an answer that needs no prompt.
const NO_PROMPT: &str = "/";
/// D-Bus errors of a session in which nobody provides the service, nor can be started to.
const NO_SERVICE: [&str; 2] = ["ServiceUnknown", "NameHasNoOwner"];
/// The service locked the entry between the search and the read.
const IS_LOCKED: &str = "Secret.Error.IsLocked";

/// The entry's matches, by object path.
#[derive(Default)]
pub(crate) struct Matches {
    unlocked: Vec<String>,
    locked: Vec<String>,
}

/// Opens sessions with the Secret Service.
pub(crate) trait Service: Send + Sync {
    type Session: Session;
    fn connect(&self) -> KeyringResult<Self::Session>;
}

/// What the Secret Service does over one session (the real one, or a fake in tests).
pub(crate) trait Session: Send + Sync {
    fn search(&self) -> KeyringResult<Matches>;
    /// Whether the default collection is locked; `false` when there is none.
    fn default_locked(&self) -> KeyringResult<bool>;
    /// Unlocks the items; may open the service's password prompt.
    fn unlock(&self, items: &[String]) -> KeyringResult<()>;
    /// Unlocks the default collection; may open the service's password prompt.
    fn unlock_default(&self) -> KeyringResult<()>;
    fn read(&self, item: &str) -> KeyringResult<Vec<u8>>;
    fn write(&self, item: &str, secret: &str) -> KeyringResult<()>;
    fn create(&self, secret: &str) -> KeyringResult<()>;
    /// Deletes the item. A service that wants it confirmed asks only with [`Unlock::Ask`].
    fn remove(&self, item: &str, unlock: Unlock) -> KeyringResult<()>;
}

/// The entry in the keyring that `Service` reaches.
pub(crate) struct Vault<S: Service> {
    service: S,
    /// Held only to take or change it, never during an access: a person may be at a prompt.
    kept: Mutex<Option<Arc<S::Session>>>,
}

impl<S: Service> Vault<S> {
    pub(crate) const fn new(service: S) -> Self {
        Self {
            service,
            kept: Mutex::new(None),
        }
    }

    fn kept(&self) -> MutexGuard<'_, Option<Arc<S::Session>>> {
        self.kept.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Runs `access` on the kept session, or on a new one when there is none or the service failed
    /// on it: a daemon that restarts takes the session with it. A new one that fails is tried once
    /// more. A person is asked about a locked entry on a new session too, because their answer to
    /// a session of a daemon that is gone would be lost. Only an access that asked the person
    /// replaces a session kept meanwhile, which may have their approval.
    fn on_session<T>(
        &self,
        unlock: Unlock,
        access: impl Fn(&S::Session) -> KeyringResult<T>,
    ) -> KeyringResult<T> {
        let kept = self.kept().clone();
        if let Some(session) = kept {
            let locked =
                unlock == Unlock::Ask && is_locked(problem_of(&find(&*session, Unlock::Never)));
            if !locked {
                let answer = access(&session);
                match problem_of(&answer) {
                    Some(KeyringProblem::Failed) => {
                        self.forget(&session);
                        return self.on_new_session(unlock, &access);
                    }
                    Some(KeyringProblem::NoService) => self.forget(&session),
                    _ => {}
                }
                return answer;
            }
        }
        let answer = self.on_new_session(unlock, &access);
        match problem_of(&answer) {
            Some(KeyringProblem::Failed) => self.on_new_session(unlock, &access),
            _ => answer,
        }
    }

    fn on_new_session<T>(
        &self,
        unlock: Unlock,
        access: impl Fn(&S::Session) -> KeyringResult<T>,
    ) -> KeyringResult<T> {
        let session = Arc::new(self.service.connect()?);
        let answer = access(&session);
        let problem = problem_of(&answer);
        if problem.is_none() && unlock == Unlock::Ask {
            let _old = self.kept().replace(session);
        } else if problem.is_none() || is_locked(problem) {
            // The kept one, if any, may have an approval.
            self.kept().get_or_insert(session);
        }
        answer
    }

    fn forget(&self, session: &Arc<S::Session>) {
        let mut kept = self.kept();
        if kept.as_ref().is_some_and(|kept| Arc::ptr_eq(kept, session)) {
            *kept = None;
        }
    }
}

fn problem_of<T>(answer: &KeyringResult<T>) -> Option<KeyringProblem> {
    answer.as_ref().err().map(|err| err.problem)
}

fn is_locked(problem: Option<KeyringProblem>) -> bool {
    matches!(
        problem,
        Some(KeyringProblem::Locked | KeyringProblem::LockedUnlisted)
    )
}

impl<S: Service> SecretBackend for Vault<S> {
    fn get(&self, unlock: Unlock) -> KeyringResult<Option<String>> {
        self.on_session(unlock, |session| {
            let Some(item) = find(session, unlock)? else {
                return Ok(None);
            };
            String::from_utf8(session.read(&item)?)
                .map(Some)
                .map_err(|_| KeyringError::new(KeyringProblem::Failed, "the entry is not text"))
        })
    }

    fn set(&self, secret: &str) -> KeyringResult<()> {
        self.on_session(Unlock::Ask, |session| match find(session, Unlock::Ask)? {
            Some(item) => session.write(&item, secret),
            None => session.create(secret),
        })
    }

    fn delete(&self, unlock: Unlock) -> KeyringResult<()> {
        self.on_session(unlock, |session| match find(session, unlock)? {
            Some(item) => session.remove(&item, unlock),
            None => Ok(()),
        })
    }
}

/// The entry, unlocked. `None` only when the service says it is not there: some list nothing while
/// locked, so no match with the default collection locked is an answer about the lock
/// ([`KeyringProblem::LockedUnlisted`]).
fn find(session: &impl Session, unlock: Unlock) -> KeyringResult<Option<String>> {
    let mut found = session.search()?;
    if found.unlocked.is_empty() && (!found.locked.is_empty() || session.default_locked()?) {
        let listed = !found.locked.is_empty();
        let opened = match unlock {
            Unlock::Never => Err(locked("the keyring is locked")),
            Unlock::Ask if listed => session.unlock(&found.locked),
            Unlock::Ask => session.unlock_default(),
        };
        opened.map_err(|mut err| {
            if err.problem == KeyringProblem::Locked && !listed {
                err.problem = KeyringProblem::LockedUnlisted;
            }
            err
        })?;
        found = session.search()?;
        // KeePassXC with its database closed lists nothing: once open, the entry still wants its
        // own approval.
        if !listed && found.unlocked.is_empty() && !found.locked.is_empty() {
            session.unlock(&found.locked)?;
            found = session.search()?;
        }
        if found.unlocked.is_empty() && !found.locked.is_empty() {
            return Err(locked("the keyring is still locked"));
        }
    }
    match found.unlocked.len() {
        0 | 1 => Ok(found.unlocked.pop()),
        count => Err(KeyringError::new(
            KeyringProblem::Failed,
            format!("{count} entries match"),
        )),
    }
}

fn locked(detail: &str) -> KeyringError {
    KeyringError::new(KeyringProblem::Locked, detail)
}

/// The Secret Service of the person's session bus.
pub(crate) struct Bus;

impl Service for Bus {
    type Session = BusSession;

    fn connect(&self) -> KeyringResult<BusSession> {
        let connection = Connection::session().map_err(|err| error_of(err.into()))?;
        let service = SecretService::connect_with_existing(EncryptionType::Dh, connection.clone())
            .map_err(error_of)?;
        Ok(BusSession {
            connection,
            service,
        })
    }
}

pub(crate) struct BusSession {
    connection: Connection,
    service: SecretService<'static>,
}

impl Session for BusSession {
    fn search(&self) -> KeyringResult<Matches> {
        let found = self.service.search_items(attributes()).map_err(error_of)?;
        Ok(Matches {
            unlocked: paths(&found.unlocked),
            locked: paths(&found.locked),
        })
    }

    fn default_locked(&self) -> KeyringResult<bool> {
        match self.service.get_default_collection() {
            Ok(collection) => collection.is_locked().map_err(error_of),
            Err(Error::NoResult) => Ok(false),
            Err(err) => Err(error_of(err)),
        }
    }

    fn unlock(&self, items: &[String]) -> KeyringResult<()> {
        let items = items
            .iter()
            .map(|path| item_at(&self.service, path))
            .collect::<KeyringResult<Vec<_>>>()?;
        let items: Vec<&Item<'_>> = items.iter().collect();
        self.service.unlock_all(&items).map_err(error_of)
    }

    fn unlock_default(&self) -> KeyringResult<()> {
        let collection = self.service.get_default_collection().map_err(error_of)?;
        collection.unlock().map_err(error_of)
    }

    fn read(&self, item: &str) -> KeyringResult<Vec<u8>> {
        item_at(&self.service, item)?.get_secret().map_err(error_of)
    }

    fn write(&self, item: &str, secret: &str) -> KeyringResult<()> {
        item_at(&self.service, item)?
            .set_secret(secret.as_bytes(), CONTENT_TYPE)
            .map_err(error_of)
    }

    fn create(&self, secret: &str) -> KeyringResult<()> {
        let collection = self.service.get_default_collection().map_err(error_of)?;
        let label = format!("keyring:{KEYRING_ACCOUNT}@{KEYRING_SERVICE}");
        collection
            .create_item(&label, attributes(), secret.as_bytes(), true, CONTENT_TYPE)
            .map_err(error_of)?;
        Ok(())
    }

    fn remove(&self, item: &str, unlock: Unlock) -> KeyringResult<()> {
        if unlock == Unlock::Ask {
            return item_at(&self.service, item)?.delete().map_err(error_of);
        }
        // `Item::delete` opens the prompt it gets. The person is not asked here, so it is left.
        let answer = self
            .connection
            .call_method(Some(SERVICE), item, Some(ITEM_INTERFACE), "Delete", &())
            .map_err(|err| error_of(err.into()))?;
        let prompt: OwnedObjectPath = answer
            .body()
            .deserialize()
            .map_err(|err| error_of(err.into()))?;
        if prompt.as_str() == NO_PROMPT {
            Ok(())
        } else {
            Err(locked("the keyring wants the deletion confirmed"))
        }
    }
}

fn attributes() -> HashMap<&'static str, &'static str> {
    HashMap::from([("service", KEYRING_SERVICE), ("username", KEYRING_ACCOUNT)])
}

fn paths(items: &[Item<'_>]) -> Vec<String> {
    items
        .iter()
        .map(|item| item.item_path.to_string())
        .collect()
}

fn item_at<'a>(service: &'a SecretService<'a>, path: &str) -> KeyringResult<Item<'a>> {
    match path.try_into() {
        Ok(path) => service.get_item_by_path(path).map_err(error_of),
        Err(err) => Err(KeyringError::new(KeyringProblem::Failed, format!("{err}"))),
    }
}

fn error_of(err: Error) -> KeyringError {
    let detail = err.to_string();
    let problem = match err {
        Error::Zbus(zbus::Error::InterfaceNotFound | zbus::Error::Address(_)) => {
            KeyringProblem::NoService
        }
        Error::Zbus(zbus::Error::InputOutput(err)) if err.kind() == ErrorKind::NotFound => {
            KeyringProblem::NoService
        }
        Error::Locked | Error::Prompt => KeyringProblem::Locked,
        Error::Unavailable => KeyringProblem::NoService,
        _ if detail.contains(IS_LOCKED) => KeyringProblem::Locked,
        _ if NO_SERVICE.iter().any(|name| detail.contains(name)) => KeyringProblem::NoService,
        _ => KeyringProblem::Failed,
    };
    KeyringError::new(problem, detail)
}

#[cfg(test)]
mod tests {
    use std::sync::mpsc::{channel, Receiver, Sender};
    use std::sync::{Arc, Mutex, MutexGuard};
    use std::time::Duration;

    use super::*;

    const ITEM: &str = "/item/1";

    /// A Secret Service on paper. A session is good only for the daemon that opened it, as in
    /// gnome-keyring: the search does not need one, the secrets do. With `confirms`, an entry is
    /// locked for each connection until the person approves it there, as in KeePassXC.
    #[derive(Default)]
    struct Daemon {
        stopped: bool,
        generation: u32,
        locked: bool,
        /// Lists nothing while locked, as KeePassXC does.
        hides_locked: bool,
        refuses_password: bool,
        confirms: bool,
        connections: u32,
        approved: Vec<u32>,
        confirms_deletion: bool,
        /// Tells that a prompt is open, and waits for the person.
        person: Option<(Sender<()>, Receiver<()>)>,
        refuses_approval: bool,
        /// The next search tells it has its answer, and waits to give it.
        slow_search: Option<(Sender<()>, Receiver<()>)>,
        /// How many of the next accesses to a secret fail.
        failures: u32,
        secret: Option<String>,
        prompts: u32,
    }

    #[derive(Clone, Default)]
    struct Fake(Arc<Mutex<Daemon>>);

    struct FakeSession {
        daemon: Fake,
        generation: u32,
        connection: u32,
    }

    impl Daemon {
        fn locked_for(&self, connection: u32) -> bool {
            self.locked || (self.confirms && !self.approved.contains(&connection))
        }
    }

    impl Fake {
        fn with(secret: &str) -> Self {
            let fake = Self::default();
            fake.daemon().secret = Some(secret.into());
            fake
        }

        fn daemon(&self) -> MutexGuard<'_, Daemon> {
            self.0.lock().unwrap()
        }

        fn restart(&self) {
            let mut daemon = self.daemon();
            daemon.generation += 1;
            daemon.approved.clear();
        }
    }

    impl Service for Fake {
        type Session = FakeSession;

        fn connect(&self) -> KeyringResult<FakeSession> {
            let mut daemon = self.daemon();
            if daemon.stopped {
                return Err(KeyringError::new(
                    KeyringProblem::NoService,
                    "ServiceUnknown",
                ));
            }
            daemon.connections += 1;
            Ok(FakeSession {
                generation: daemon.generation,
                connection: daemon.connections,
                daemon: self.clone(),
            })
        }
    }

    impl FakeSession {
        fn secrets(&self) -> KeyringResult<MutexGuard<'_, Daemon>> {
            let mut daemon = self.daemon.daemon();
            if daemon.generation != self.generation {
                return Err(KeyringError::new(KeyringProblem::Failed, "NoSession"));
            }
            if daemon.failures > 0 {
                daemon.failures -= 1;
                return Err(KeyringError::new(KeyringProblem::Failed, "NoReply"));
            }
            assert!(
                !daemon.locked_for(self.connection),
                "a secret was asked of a locked keyring"
            );
            Ok(daemon)
        }

        fn prompt(&self, approves: bool) -> KeyringResult<()> {
            let person = {
                let mut daemon = self.daemon.daemon();
                daemon.prompts += 1;
                daemon.person.take()
            };
            if let Some((opened, answered)) = person {
                opened.send(()).unwrap();
                answered.recv().unwrap();
            }
            let mut daemon = self.daemon.daemon();
            if daemon.refuses_password || (approves && daemon.refuses_approval) {
                return Err(locked("prompt dismissed"));
            }
            daemon.locked = false;
            if approves {
                daemon.approved.push(self.connection);
            }
            Ok(())
        }
    }

    impl Session for FakeSession {
        fn search(&self) -> KeyringResult<Matches> {
            let mut daemon = self.daemon.daemon();
            let mut found = Matches::default();
            if daemon.secret.is_some() {
                if !daemon.locked_for(self.connection) {
                    found.unlocked.push(ITEM.into());
                } else if !(daemon.hides_locked && daemon.locked) {
                    // Once the database is open, an entry that wants an approval is listed.
                    found.locked.push(ITEM.into());
                }
            }
            let slow = daemon.slow_search.take();
            drop(daemon);
            if let Some((searched, go_on)) = slow {
                searched.send(()).unwrap();
                go_on.recv().unwrap();
            }
            Ok(found)
        }

        fn default_locked(&self) -> KeyringResult<bool> {
            Ok(self.daemon.daemon().locked)
        }

        fn unlock(&self, items: &[String]) -> KeyringResult<()> {
            assert_eq!(items, [ITEM]);
            self.prompt(true)
        }

        fn unlock_default(&self) -> KeyringResult<()> {
            self.prompt(false)
        }

        fn read(&self, item: &str) -> KeyringResult<Vec<u8>> {
            assert_eq!(item, ITEM);
            let secret = self.secrets()?.secret.clone();
            Ok(secret.unwrap().into_bytes())
        }

        fn write(&self, item: &str, secret: &str) -> KeyringResult<()> {
            assert_eq!(item, ITEM);
            self.secrets()?.secret = Some(secret.into());
            Ok(())
        }

        fn create(&self, secret: &str) -> KeyringResult<()> {
            let mut daemon = self.secrets()?;
            assert_eq!(
                daemon.secret, None,
                "a second entry for the same credential"
            );
            daemon.secret = Some(secret.into());
            Ok(())
        }

        fn remove(&self, item: &str, unlock: Unlock) -> KeyringResult<()> {
            assert_eq!(item, ITEM);
            if self.secrets()?.confirms_deletion {
                if unlock == Unlock::Never {
                    return Err(locked("a prompt was left"));
                }
                self.prompt(true)?;
            }
            self.secrets()?.secret = None;
            Ok(())
        }
    }

    fn problem<T: std::fmt::Debug>(answer: KeyringResult<T>) -> KeyringProblem {
        answer.unwrap_err().problem
    }

    #[test]
    fn the_credential_is_read_again_after_the_service_restarts() {
        let fake = Fake::with("eclp_a");
        let vault = Vault::new(fake.clone());
        assert_eq!(vault.get(Unlock::Never).unwrap().as_deref(), Some("eclp_a"));
        fake.restart();
        assert_eq!(vault.get(Unlock::Never).unwrap().as_deref(), Some("eclp_a"));
        fake.restart();
        vault.set("eclp_b").unwrap();
        assert_eq!(fake.daemon().secret.as_deref(), Some("eclp_b"));
        fake.restart();
        vault.delete(Unlock::Never).unwrap();
        assert_eq!(vault.get(Unlock::Never).unwrap(), None);
    }

    #[test]
    fn a_service_that_starts_after_the_app_is_found() {
        let fake = Fake::with("eclp_a");
        fake.daemon().stopped = true;
        let vault = Vault::new(fake.clone());
        assert_eq!(problem(vault.get(Unlock::Never)), KeyringProblem::NoService);
        fake.daemon().stopped = false;
        assert_eq!(vault.get(Unlock::Never).unwrap().as_deref(), Some("eclp_a"));
    }

    #[test]
    fn a_service_that_fails_once_is_asked_again_and_only_once() {
        let fake = Fake::with("eclp_a");
        let vault = Vault::new(fake.clone());
        fake.daemon().failures = 1;
        assert_eq!(vault.get(Unlock::Never).unwrap().as_deref(), Some("eclp_a"));
        fake.daemon().failures = 3;
        assert_eq!(problem(vault.get(Unlock::Never)), KeyringProblem::Failed);
        assert_eq!(fake.daemon().failures, 1);
    }

    #[test]
    fn a_quiet_read_of_a_locked_keyring_never_opens_a_prompt() {
        for hides_locked in [false, true] {
            let fake = Fake::with("eclp_a");
            fake.daemon().locked = true;
            fake.daemon().hides_locked = hides_locked;
            let vault = Vault::new(fake.clone());
            let expected = if hides_locked {
                KeyringProblem::LockedUnlisted
            } else {
                KeyringProblem::Locked
            };
            for _ in 0..50 {
                assert_eq!(problem(vault.get(Unlock::Never)), expected);
                assert_eq!(problem(vault.delete(Unlock::Never)), expected);
            }
            assert_eq!(fake.daemon().prompts, 0);

            // Asked by the person: one prompt, and the quiet reads work from then on.
            assert_eq!(vault.get(Unlock::Ask).unwrap().as_deref(), Some("eclp_a"));
            assert_eq!(vault.get(Unlock::Never).unwrap().as_deref(), Some("eclp_a"));
            assert_eq!(fake.daemon().prompts, 1);
        }
    }

    #[test]
    fn an_approval_lasts_until_the_service_restarts() {
        let fake = Fake::with("eclp_a");
        fake.daemon().confirms = true;
        let vault = Vault::new(fake.clone());
        assert_eq!(problem(vault.get(Unlock::Never)), KeyringProblem::Locked);
        assert_eq!(vault.get(Unlock::Ask).unwrap().as_deref(), Some("eclp_a"));
        for _ in 0..50 {
            assert_eq!(vault.get(Unlock::Never).unwrap().as_deref(), Some("eclp_a"));
        }
        vault.set("eclp_b").unwrap();
        assert_eq!(vault.get(Unlock::Never).unwrap().as_deref(), Some("eclp_b"));
        assert_eq!(fake.daemon().prompts, 1);

        // Another daemon knows neither the approval nor the session: one prompt again.
        fake.restart();
        assert_eq!(problem(vault.get(Unlock::Never)), KeyringProblem::Locked);
        assert_eq!(fake.daemon().prompts, 1);
        assert_eq!(vault.get(Unlock::Ask).unwrap().as_deref(), Some("eclp_b"));
        assert_eq!(vault.get(Unlock::Never).unwrap().as_deref(), Some("eclp_b"));
        assert_eq!(fake.daemon().prompts, 2);
    }

    /// KeePassXC with `UnlockBeforeSearch` off: closed, it lists nothing; open, it wants the entry
    /// approved for the connection.
    fn closed_database() -> Fake {
        let fake = Fake::with("eclp_a");
        let mut daemon = fake.daemon();
        daemon.confirms = true;
        daemon.locked = true;
        daemon.hides_locked = true;
        drop(daemon);
        fake
    }

    #[test]
    fn one_request_opens_the_database_and_asks_for_the_approval() {
        let fake = closed_database();
        let vault = Vault::new(fake.clone());
        assert_eq!(
            problem(vault.get(Unlock::Never)),
            KeyringProblem::LockedUnlisted
        );
        assert_eq!(fake.daemon().prompts, 0);
        assert_eq!(vault.get(Unlock::Ask).unwrap().as_deref(), Some("eclp_a"));
        assert_eq!(fake.daemon().prompts, 2);
        assert_eq!(vault.get(Unlock::Never).unwrap().as_deref(), Some("eclp_a"));
        assert_eq!(fake.daemon().prompts, 2);
    }

    #[test]
    fn a_dismissed_approval_after_the_database_opens_is_a_locked_keyring() {
        let fake = closed_database();
        fake.daemon().refuses_approval = true;
        let vault = Vault::new(fake.clone());
        assert_eq!(problem(vault.get(Unlock::Ask)), KeyringProblem::Locked);
        assert_eq!(fake.daemon().prompts, 2);
        assert_eq!(problem(vault.get(Unlock::Never)), KeyringProblem::Locked);
        assert_eq!(fake.daemon().prompts, 2);
    }

    #[test]
    fn a_quiet_read_that_ends_late_does_not_replace_an_approved_connection() {
        let fake = Fake::with("eclp_a");
        fake.daemon().confirms = true;
        let vault = Arc::new(Vault::new(fake.clone()));
        // A daemon that has just restarted: the quiet read finds nothing yet.
        fake.daemon().secret = None;
        let (searched, search) = channel();
        let (go_on, waiting) = channel();
        fake.daemon().slow_search = Some((searched, waiting));
        let quiet = {
            let vault = Arc::clone(&vault);
            std::thread::spawn(move || vault.get(Unlock::Never))
        };
        search.recv().unwrap();
        // Meanwhile the entry is there, and the person approves it.
        fake.daemon().secret = Some("eclp_a".into());
        assert_eq!(vault.get(Unlock::Ask).unwrap().as_deref(), Some("eclp_a"));
        go_on.send(()).unwrap();
        assert_eq!(quiet.join().unwrap().unwrap(), None);
        assert_eq!(vault.get(Unlock::Never).unwrap().as_deref(), Some("eclp_a"));
        assert_eq!(fake.daemon().prompts, 1);
    }

    #[test]
    fn a_dismissed_prompt_leaves_an_approval_as_it_was() {
        let fake = Fake::with("eclp_a");
        fake.daemon().confirms = true;
        fake.daemon().confirms_deletion = true;
        let vault = Vault::new(fake.clone());
        vault.get(Unlock::Ask).unwrap();
        fake.daemon().refuses_password = true;
        assert_eq!(problem(vault.delete(Unlock::Ask)), KeyringProblem::Locked);
        assert_eq!(fake.daemon().prompts, 2);
        assert_eq!(vault.get(Unlock::Never).unwrap().as_deref(), Some("eclp_a"));
    }

    #[test]
    fn a_quiet_deletion_the_service_wants_confirmed_opens_no_prompt() {
        let fake = Fake::with("eclp_a");
        fake.daemon().confirms_deletion = true;
        let vault = Vault::new(fake.clone());
        for _ in 0..3 {
            assert_eq!(problem(vault.delete(Unlock::Never)), KeyringProblem::Locked);
        }
        assert_eq!(fake.daemon().prompts, 0);
        vault.delete(Unlock::Ask).unwrap();
        assert_eq!(fake.daemon().prompts, 1);
        assert_eq!(fake.daemon().secret, None);
    }

    #[test]
    fn a_person_at_a_prompt_stops_no_quiet_read() {
        let fake = Fake::with("eclp_a");
        fake.daemon().confirms = true;
        let vault = Arc::new(Vault::new(fake.clone()));
        assert_eq!(problem(vault.get(Unlock::Never)), KeyringProblem::Locked);
        let (opened, prompt) = channel();
        let (person, answered) = channel();
        fake.daemon().person = Some((opened, answered));
        let asking = {
            let vault = Arc::clone(&vault);
            std::thread::spawn(move || vault.get(Unlock::Ask))
        };
        prompt.recv().unwrap();

        let (done, quiet) = channel();
        let reading = Arc::clone(&vault);
        std::thread::spawn(move || done.send(problem(reading.get(Unlock::Never))));
        let read = quiet.recv_timeout(Duration::from_secs(10));
        person.send(()).unwrap();
        assert_eq!(read, Ok(KeyringProblem::Locked));
        assert_eq!(asking.join().unwrap().unwrap().as_deref(), Some("eclp_a"));
        assert_eq!(vault.get(Unlock::Never).unwrap().as_deref(), Some("eclp_a"));
        assert_eq!(fake.daemon().prompts, 1);
    }

    #[test]
    fn a_dismissed_prompt_is_a_locked_keyring_and_changes_nothing() {
        let fake = Fake::with("eclp_a");
        fake.daemon().locked = true;
        fake.daemon().refuses_password = true;
        let vault = Vault::new(fake.clone());
        assert_eq!(problem(vault.get(Unlock::Ask)), KeyringProblem::Locked);
        assert_eq!(fake.daemon().prompts, 1);
        assert_eq!(problem(vault.set("eclp_b")), KeyringProblem::Locked);
        assert_eq!(problem(vault.delete(Unlock::Ask)), KeyringProblem::Locked);
        assert_eq!(fake.daemon().secret.as_deref(), Some("eclp_a"));

        fake.daemon().hides_locked = true;
        assert_eq!(
            problem(vault.get(Unlock::Ask)),
            KeyringProblem::LockedUnlisted
        );
    }

    #[test]
    fn an_entry_that_is_not_there_is_not_an_error() {
        let fake = Fake::default();
        let vault = Vault::new(fake.clone());
        assert_eq!(vault.get(Unlock::Never).unwrap(), None);
        vault.delete(Unlock::Never).unwrap();
        vault.set("eclp_a").unwrap();
        vault.set("eclp_b").unwrap();
        assert_eq!(vault.get(Unlock::Never).unwrap().as_deref(), Some("eclp_b"));
        assert_eq!(fake.daemon().prompts, 0);
    }

    #[test]
    fn the_errors_of_the_service_are_told_apart() {
        for (err, expected) in [
            (Error::Locked, KeyringProblem::Locked),
            (Error::Prompt, KeyringProblem::Locked),
            (Error::Unavailable, KeyringProblem::NoService),
            (Error::PromptDisconnected, KeyringProblem::Failed),
            (Error::NoResult, KeyringProblem::Failed),
        ] {
            assert_eq!(error_of(err).problem, expected);
        }
    }
}
