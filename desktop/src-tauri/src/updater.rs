//! Automatic updates through the Tauri updater: the eclume server serves the `latest.json`
//! manifest at `<web_url>/downloads/`, and the package is checked against the minisign key in
//! `tauri.conf.json` before installing. Never installs or restarts during
//! recording, dictation or sync.
//!
//! The updater HTTP client trusts the server like sync ([`AppState::trust`]): the CA pinned
//! at first run is the only root (`tls_certs_only`); a manually chosen CA is added to system
//! roots (`tls_certs_merge`); without a custom CA, uses the default client. An unreadable pinned
//! CA, or one with multiple certificates, skips the check (logged), without using system roots.
//! The package is still checked by minisign; pinned TLS protects `latest.json` and the download.
//!
//! A person can also ask ([`check_update`], [`install_update`]): the same path, one job at a
//! time, with every phase published as [`UpdateState`]. On a Linux package the app asks `pkexec`
//! itself, so a refused password is one prompt and an outcome of its own, and the automatic check
//! does not ask again for that version while the app runs.

use std::path::Path;
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use anyhow::{bail, Context, Result};
use eclume_sync::transport::TrustMode;
use serde::Serialize;
use tauri::{AppHandle, Emitter, Manager, Url};
use tauri_plugin_updater::{Error as PluginError, Update, UpdaterExt};

use crate::dictation::{self, Phase};
use crate::state::{AppState, AppStatus};

/// The event that carries each new [`UpdateState`] to the window.
const CHANGED: &str = "update-changed";
/// How often a job a person asked for looks for the app to become idle.
const IDLE_POLL: Duration = Duration::from_secs(5);

/// Wait after opening the app to avoid competing with startup.
const FIRST_CHECK: Duration = Duration::from_secs(30);
/// Interval between checks.
const INTERVAL: Duration = Duration::from_secs(6 * 60 * 60);

/// First retry after a skipped or failed tick; it doubles up to [`RETRY_MAX`].
const RETRY_BASE: Duration = Duration::from_secs(5 * 60);
/// The longest wait between retries.
const RETRY_MAX: Duration = Duration::from_secs(60 * 60);

/// How long to sleep before the next tick: a full [`INTERVAL`] after a completed check, a short
/// bounded backoff after a skipped (app busy) or failed one. `attempts` counts the consecutive
/// ticks that did not complete, this one included.
fn next_delay(completed: bool, attempts: u32) -> Duration {
    if completed {
        return INTERVAL;
    }
    let doublings = attempts.saturating_sub(1).min(16);
    RETRY_BASE.saturating_mul(1 << doublings).min(RETRY_MAX)
}

/// Where the eclume server publishes the updater manifest.
fn endpoint(web_url: &str) -> Result<Url> {
    let url = format!("{}/downloads/latest.json", web_url.trim_end_matches('/'));
    Url::parse(&url).with_context(|| format!("invalid update URL: {url}"))
}

/// Updater client roots.
enum Roots {
    /// No custom server CA: the default client.
    Default,
    /// Manually chosen CA: added to system roots.
    Merge(Vec<reqwest::Certificate>),
    /// CA pinned at first run: the only root.
    Only(reqwest::Certificate),
}

/// Roots based on sync trust; the pinned CA must have exactly one certificate.
fn roots(trust: &TrustMode) -> Result<Roots> {
    match trust {
        TrustMode::PlatformPlus(None) => Ok(Roots::Default),
        TrustMode::PlatformPlus(Some(path)) => Ok(Roots::Merge(read_certs(path)?)),
        TrustMode::Pinned(path) => {
            let mut certs = read_certs(path)?;
            if certs.len() != 1 {
                bail!(
                    "the CA pinned at {} has {} certificates; expected exactly one",
                    path.display(),
                    certs.len()
                );
            }
            Ok(Roots::Only(certs.remove(0)))
        }
    }
}

/// Certificates from a PEM; a file without any is an error.
fn read_certs(path: &Path) -> Result<Vec<reqwest::Certificate>> {
    let pem = std::fs::read(path)
        .with_context(|| format!("failed to read the extra CA at {}", path.display()))?;
    let certs = reqwest::Certificate::from_pem_bundle(&pem)
        .with_context(|| format!("invalid PEM at {}", path.display()))?;
    if certs.is_empty() {
        bail!("no certificates in PEM {}", path.display());
    }
    Ok(certs)
}

/// What keeps the app from installing or restarting now.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Busy {
    Recording,
    Syncing,
    Dictating,
}

/// Why a check or an install did not finish.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Reason {
    /// A development build does not update itself.
    Development,
    NoServer,
    /// The pinned CA cannot be read.
    Ca,
    Unreachable,
    /// The server answered without a usable manifest.
    Manifest,
    Download,
    Install,
}

/// What the window shows about updates.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize)]
#[serde(tag = "state", rename_all = "snake_case")]
pub enum UpdateState {
    /// Nothing checked since the app opened.
    #[default]
    Idle,
    Checking,
    Current {
        version: String,
    },
    Available {
        version: String,
        notes: Option<String>,
    },
    Downloading {
        version: String,
    },
    Waiting {
        version: String,
        busy: Busy,
    },
    /// The system may be asking for the administrator password.
    Installing {
        version: String,
    },
    /// `busy` holds the restart back.
    Installed {
        version: String,
        busy: Option<Busy>,
    },
    /// The password prompt was refused or closed; the version stays installable.
    Refused {
        version: String,
    },
    Failed {
        reason: Reason,
        detail: String,
    },
}

/// What the jobs remember while the app runs; its lock is the job itself.
#[derive(Default)]
struct Memory {
    /// A version whose password prompt did not end in an install: the automatic check leaves it.
    held: Option<String>,
    /// A version installed and waiting for the restart.
    installed: Option<String>,
}

/// The updater, managed by the app.
#[derive(Default)]
pub struct Updater {
    /// Held by the one check or install that runs.
    job: Arc<tokio::sync::Mutex<Memory>>,
    state: Mutex<UpdateState>,
}

impl Updater {
    fn state(&self) -> UpdateState {
        self.state
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .clone()
    }
}

fn publish(app: &AppHandle, next: UpdateState) {
    *app.state::<Updater>()
        .state
        .lock()
        .unwrap_or_else(PoisonError::into_inner) = next.clone();
    let _ = app.emit(CHANGED, next);
}

fn busy_with(status: AppStatus, dictating: bool) -> Option<Busy> {
    match status {
        AppStatus::Recording => Some(Busy::Recording),
        _ if dictating => Some(Busy::Dictating),
        AppStatus::Syncing => Some(Busy::Syncing),
        AppStatus::Idle => None,
    }
}

fn busy(app: &AppHandle) -> Option<Busy> {
    let dictating = dictation::dictation_status(app.clone()).phase != Phase::Idle;
    // A state that cannot be read counts as recording: never install over it.
    let status = app
        .state::<AppState>()
        .status()
        .unwrap_or(AppStatus::Recording);
    busy_with(status, dictating)
}

/// How one check or install ended.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Checked {
    /// No newer version.
    Current,
    /// A newer version is there and this job does not install it.
    Offered,
    /// A newer version was installed and the restart is pending.
    Installed,
    /// A newer version was downloaded but the app was busy: nothing installed, retry soon.
    Deferred,
    /// The password prompt did not end in an install.
    NotInstalled,
}

/// Whether the automatic check waits the full interval: anything that would only raise the
/// password prompt again does.
fn completed(checked: Checked) -> bool {
    matches!(
        checked,
        Checked::Current | Checked::Offered | Checked::NotInstalled
    )
}

/// Who started the job.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Job {
    /// The timer: installs on its own, unless the version is held.
    Automatic,
    /// A person asked what there is.
    Check,
    /// A person clicked Install.
    Install,
}

fn installs(job: Job, held: Option<&str>, version: &str) -> bool {
    match job {
        Job::Automatic => held != Some(version),
        Job::Check => false,
        Job::Install => true,
    }
}

/// A job that did not finish: why, for the window, and the error, for the log.
struct Failure(Reason, anyhow::Error);

/// The newer version the server publishes, if any.
async fn find(app: &AppHandle) -> Result<Option<Update>, Failure> {
    let state = app.state::<AppState>();
    let url = state
        .web_url()
        .and_then(|web_url| endpoint(&web_url))
        .map_err(|err| Failure(Reason::NoServer, err))?;
    let manifest = |err: PluginError| Failure(Reason::Manifest, err.into());
    let mut builder = app
        .updater_builder()
        .endpoints(vec![url.clone()])
        .map_err(manifest)?;
    let trust = state.trust().map_err(|err| Failure(Reason::Ca, err))?;
    match roots(&trust) {
        Ok(Roots::Default) => {}
        Ok(Roots::Merge(certs)) => {
            builder = builder.configure_client(move |client| client.tls_certs_merge(certs.clone()));
        }
        Ok(Roots::Only(root)) => {
            builder = builder.configure_client(move |client| client.tls_certs_only([root.clone()]));
        }
        // An unreadable pinned CA stops the check: system roots do not replace it.
        Err(err) if matches!(trust, TrustMode::Pinned(_)) => {
            return Err(Failure(Reason::Ca, err.context("update not checked")));
        }
        // An unreadable manually chosen CA does not stop the check: system roots may still suffice.
        Err(err) => log::warn!("update without the extra CA: {err:#}"),
    }
    let updater = builder.build().map_err(manifest)?;
    updater.check().await.map_err(|err| {
        let reason = if matches!(err, PluginError::Reqwest(_)) {
            Reason::Unreachable
        } else {
            Reason::Manifest
        };
        Failure(
            reason,
            anyhow::Error::from(err).context(format!("failed to check {url}")),
        )
    })
}

/// Why an install did not happen.
#[derive(Debug)]
enum NotInstalled {
    Refused,
    Failed(anyhow::Error),
}

/// How `pkexec` ended: 126 is a dismissed prompt, 127 a refused authorization.
#[cfg(target_os = "linux")]
fn elevated(code: Option<i32>) -> Result<(), NotInstalled> {
    match code {
        Some(0) => Ok(()),
        Some(126 | 127) => Err(NotInstalled::Refused),
        code => Err(NotInstalled::Failed(anyhow::anyhow!(
            "the package manager ended with {code:?}"
        ))),
    }
}

/// The command and file extension that install the Linux package this app came from.
#[cfg(target_os = "linux")]
fn package() -> Option<(&'static str, &'static str, &'static str)> {
    use tauri::utils::config::BundleType;

    match tauri::utils::platform::bundle_type() {
        Some(BundleType::Deb) => Some(("dpkg", "-i", "deb")),
        Some(BundleType::Rpm) => Some(("rpm", "-U", "rpm")),
        _ => None,
    }
}

/// Installs the verified package with one password prompt; `None` without `pkexec`. The plugin
/// follows a dismissed prompt with a second one and hides which of the two failed.
#[cfg(target_os = "linux")]
fn install_package(bytes: &[u8]) -> Option<Result<(), NotInstalled>> {
    use std::os::unix::fs::DirBuilderExt;

    let (command, flag, extension) = package()?;
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |since| since.as_nanos());
    let dir = std::env::temp_dir().join(format!("eclume-update-{}-{nanos}", std::process::id()));
    let file = dir.join(format!("package.{extension}"));
    // Created anew and private: nothing else writes what `pkexec` reads.
    let written = std::fs::DirBuilder::new()
        .mode(0o700)
        .create(&dir)
        .and_then(|()| std::fs::write(&file, bytes));
    let ended = written.and_then(|()| {
        std::process::Command::new("pkexec")
            .args([command, flag])
            .arg(&file)
            .status()
    });
    let _ = std::fs::remove_dir_all(&dir);
    match ended {
        Ok(status) => Some(elevated(status.code())),
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => None,
        Err(err) => Some(Err(NotInstalled::Failed(err.into()))),
    }
}

/// Installs a package already verified by `download`.
fn install(update: &Update, bytes: Vec<u8>) -> Result<(), NotInstalled> {
    #[cfg(target_os = "linux")]
    if let Some(result) = install_package(&bytes) {
        return result;
    }
    // On Windows, `install` opens the installer in passive mode and exits the app.
    update.install(bytes).map_err(|err| match err {
        PluginError::AuthenticationFailed => NotInstalled::Refused,
        err => NotInstalled::Failed(err.into()),
    })
}

/// Whether installing on this system raises a password prompt.
#[cfg(target_os = "linux")]
fn prompts() -> bool {
    package().is_some()
}

#[cfg(not(target_os = "linux"))]
fn prompts() -> bool {
    false
}

/// Restarts once the app is idle. A person's job waits for it; the automatic one comes back later.
async fn restart(app: &AppHandle, job: Job, version: String) -> Checked {
    loop {
        let busy = busy(app);
        publish(
            app,
            UpdateState::Installed {
                version: version.clone(),
                busy,
            },
        );
        match busy {
            // Linux and macOS: the new version takes effect after reopening.
            None => app.restart(),
            Some(_) if job == Job::Automatic => return Checked::Installed,
            Some(_) => tokio::time::sleep(IDLE_POLL).await,
        }
    }
}

/// Checks and, as `job` says, downloads and installs a new version.
async fn check_and_install(
    app: &AppHandle,
    job: Job,
    memory: &mut Memory,
) -> Result<Checked, Failure> {
    // Installed already: installing it again would ask for the password again.
    if let Some(version) = memory.installed.clone() {
        return Ok(restart(app, job, version).await);
    }
    publish(app, UpdateState::Checking);
    let Some(update) = find(app).await? else {
        publish(
            app,
            UpdateState::Current {
                version: env!("CARGO_PKG_VERSION").to_string(),
            },
        );
        return Ok(Checked::Current);
    };
    let version = update.version.clone();
    if !installs(job, memory.held.as_deref(), &version) {
        publish(
            app,
            UpdateState::Available {
                version,
                notes: update.body.clone(),
            },
        );
        return Ok(Checked::Offered);
    }
    log::info!("version {version} available; downloading");
    publish(
        app,
        UpdateState::Downloading {
            version: version.clone(),
        },
    );
    let bytes = update
        .download(|_, _| {}, || {})
        .await
        .map_err(|err| Failure(Reason::Download, err.into()))?;
    while let Some(busy) = busy(app) {
        publish(
            app,
            UpdateState::Waiting {
                version: version.clone(),
                busy,
            },
        );
        if job == Job::Automatic {
            log::info!("update {version} deferred: the app is not idle");
            return Ok(Checked::Deferred);
        }
        tokio::time::sleep(IDLE_POLL).await;
    }
    // The notes go into the "Updated to X" notice on the next launch.
    if let Err(err) = app
        .state::<AppState>()
        .record_pending_update(&version, update.body.clone())
    {
        log::warn!("failed to save notes for version {version}: {err:#}");
    }
    publish(
        app,
        UpdateState::Installing {
            version: version.clone(),
        },
    );
    // Off the async threads: the password prompt blocks until the person answers.
    let installed = tauri::async_runtime::spawn_blocking(move || install(&update, bytes))
        .await
        .unwrap_or_else(|err| Err(NotInstalled::Failed(err.into())));
    match installed {
        Ok(()) => {
            log::info!("version {version} installed");
            memory.installed = Some(version.clone());
            Ok(restart(app, job, version).await)
        }
        Err(NotInstalled::Refused) => {
            log::warn!("update {version}: the password prompt was refused or closed");
            memory.held = Some(version.clone());
            publish(app, UpdateState::Refused { version });
            Ok(Checked::NotInstalled)
        }
        Err(NotInstalled::Failed(err)) => {
            if !prompts() {
                return Err(Failure(Reason::Install, err));
            }
            memory.held = Some(version);
            log::warn!("update: {err:#}");
            publish(app, failed(Reason::Install, &err));
            Ok(Checked::NotInstalled)
        }
    }
}

fn failed(reason: Reason, err: &anyhow::Error) -> UpdateState {
    UpdateState::Failed {
        reason,
        detail: format!("{err:#}"),
    }
}

/// Runs one job under its lock, in a subtask: a panic is logged and the loop continues.
async fn run(
    app: AppHandle,
    job: Job,
    mut memory: tokio::sync::OwnedMutexGuard<Memory>,
) -> Option<Checked> {
    let task = {
        let app = app.clone();
        tauri::async_runtime::spawn(async move {
            check_and_install(&app, job, &mut memory)
                .await
                .map_err(|Failure(reason, err)| {
                    log::warn!("update: {err:#}");
                    publish(&app, failed(reason, &err));
                })
        })
    };
    match task.await {
        Ok(checked) => checked.ok(),
        Err(err) => {
            log::error!("update check interrupted: {err}");
            publish(&app, failed(Reason::Install, &err.into()));
            None
        }
    }
}

/// Starts a person's job, unless one is running: the window then follows that one.
fn ask(app: AppHandle, job: Job) -> UpdateState {
    if cfg!(debug_assertions) {
        publish(
            &app,
            UpdateState::Failed {
                reason: Reason::Development,
                detail: String::new(),
            },
        );
    } else if let Ok(memory) = app.state::<Updater>().job.clone().try_lock_owned() {
        publish(&app, UpdateState::Checking);
        tauri::async_runtime::spawn(run(app.clone(), job, memory));
    }
    app.state::<Updater>().state()
}

#[tauri::command]
pub fn update_status(app: AppHandle) -> UpdateState {
    app.state::<Updater>().state()
}

#[tauri::command]
pub fn check_update(app: AppHandle) -> UpdateState {
    ask(app, Job::Check)
}

#[tauri::command]
pub fn install_update(app: AppHandle) -> UpdateState {
    ask(app, Job::Install)
}

/// Checks for updates 30 s after launch and every 6 h. Debug builds do not update themselves.
pub fn spawn(app: AppHandle) {
    if cfg!(debug_assertions) {
        return;
    }
    tauri::async_runtime::spawn(async move {
        tokio::time::sleep(FIRST_CHECK).await;
        let mut attempts = 0u32;
        loop {
            let mut done = false;
            if busy(&app).is_none() {
                let memory = app.state::<Updater>().job.clone().lock_owned().await;
                done = run(app.clone(), Job::Automatic, memory)
                    .await
                    .is_some_and(completed);
            }
            // A tick skipped (app busy) or failed retries soon, never after a full INTERVAL.
            attempts = if done { 0 } else { attempts.saturating_add(1) };
            tokio::time::sleep(next_delay(done, attempts)).await;
        }
    });
}

#[cfg(test)]
mod tests {
    use eclume_sync::transport::TrustMode;

    use super::{
        busy_with, completed, endpoint, installs, next_delay, roots, Busy, Checked, Job, Roots,
        UpdateState, INTERVAL, RETRY_BASE, RETRY_MAX,
    };
    use crate::state::AppStatus;

    const CA: &str = "-----BEGIN CERTIFICATE-----
MIIBhTCCASugAwIBAgIUZq/L15v8O8Pr4T/lykPSvtBCcvUwCgYIKoZIzj0EAwIw
FzEVMBMGA1UEAwwMZWNsdW1lIHRlc3RlMCAXDTI2MDkyNTEwNDQxNloYDzIxMjYw
OTAxMTA0NDE2WjAXMRUwEwYDVQQDDAxlY2x1bWUgdGVzdGUwWTATBgcqhkjOPQIB
BggqhkjOPQMBBwNCAAT1ysTldR1/rP5BmL3/VwD/J65t9C2TgTHLU+KacwJUxp0j
HhwK1AvDPl/7YVivmDUEI+D4dqmuaubJ9gfOZ2rMo1MwUTAdBgNVHQ4EFgQUn3Sk
yWf7HZqHcVA58oNJGvraVyMwHwYDVR0jBBgwFoAUn3SkyWf7HZqHcVA58oNJGvra
VyMwDwYDVR0TAQH/BAUwAwEB/zAKBggqhkjOPQQDAgNIADBFAiAqogMqxEP541HD
urwVrn2LuMQiFhpsFqzijXlyfFPQmgIhALpw58Bg8XjfqCOaXRJ53v7gVlG7SPkr
8cZ14kyIWDAT
-----END CERTIFICATE-----\n";

    #[test]
    fn no_custom_ca_uses_default_client() {
        assert!(matches!(
            roots(&TrustMode::PlatformPlus(None)),
            Ok(Roots::Default)
        ));
    }

    #[test]
    fn extra_ca_becomes_updater_client_root() {
        let dir = std::env::temp_dir().join(format!("eclume-updater-ca-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("eclume-root.crt");
        let chosen = || TrustMode::PlatformPlus(Some(path.clone()));
        let pinned = || TrustMode::Pinned(path.clone());

        std::fs::write(&path, CA).unwrap();
        assert!(matches!(roots(&pinned()), Ok(Roots::Only(_))));

        // Manually chosen, both are added to system roots; pinned, two certificates are rejected.
        std::fs::write(&path, format!("{CA}{CA}")).unwrap();
        let Ok(Roots::Merge(certs)) = roots(&chosen()) else {
            panic!("the manually chosen CA is added to system roots");
        };
        assert_eq!(certs.len(), 2);
        assert!(roots(&pinned()).is_err());

        std::fs::write(&path, "sem certificado").unwrap();
        assert!(roots(&chosen()).is_err());
        assert!(roots(&pinned()).is_err());
        let missing = TrustMode::Pinned(dir.join("nao-existe.pem"));
        assert!(roots(&missing).is_err());
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn endpoint_is_in_web_url_downloads() {
        assert_eq!(
            endpoint("https://192.0.2.10:8443").unwrap().as_str(),
            "https://192.0.2.10:8443/downloads/latest.json"
        );
        assert_eq!(
            endpoint("https://eclume.local/").unwrap().as_str(),
            "https://eclume.local/downloads/latest.json"
        );
    }

    #[test]
    fn updater_waits_the_full_interval_only_after_a_completed_check() {
        assert_eq!(next_delay(true, 0), INTERVAL);
        assert_eq!(next_delay(true, 7), INTERVAL);
    }

    #[test]
    fn updater_retries_a_skipped_or_failed_tick_on_a_short_backoff() {
        assert_eq!(next_delay(false, 1), RETRY_BASE);
        assert_eq!(next_delay(false, 2), RETRY_BASE * 2);
        assert_eq!(next_delay(false, 3), RETRY_BASE * 4);
    }

    #[test]
    fn updater_backoff_is_bounded_and_never_overflows() {
        assert_eq!(next_delay(false, 6), RETRY_MAX);
        assert_eq!(next_delay(false, 1000), RETRY_MAX);
        assert_eq!(next_delay(false, u32::MAX), RETRY_MAX);
        assert!(RETRY_MAX < INTERVAL);
    }

    #[test]
    fn busy_covers_recording_dictation_and_sync() {
        assert_eq!(busy_with(AppStatus::Idle, false), None);
        assert_eq!(busy_with(AppStatus::Idle, true), Some(Busy::Dictating));
        assert_eq!(busy_with(AppStatus::Syncing, false), Some(Busy::Syncing));
        assert_eq!(busy_with(AppStatus::Recording, true), Some(Busy::Recording));
    }

    #[test]
    fn a_held_version_installs_only_at_a_click() {
        assert!(installs(Job::Automatic, None, "1.0.0"));
        assert!(!installs(Job::Automatic, Some("1.0.0"), "1.0.0"));
        assert!(installs(Job::Automatic, Some("1.0.0"), "1.0.1"));
        assert!(installs(Job::Install, Some("1.0.0"), "1.0.0"));
        assert!(!installs(Job::Check, None, "1.0.0"));
    }

    #[test]
    fn a_refused_password_prompt_never_retries_on_the_short_backoff() {
        assert_eq!(next_delay(completed(Checked::NotInstalled), 0), INTERVAL);
        assert_eq!(next_delay(completed(Checked::Offered), 0), INTERVAL);
        assert!(!completed(Checked::Deferred));
        assert!(!completed(Checked::Installed));
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn pkexec_126_and_127_are_a_refusal() {
        use super::{elevated, NotInstalled};

        assert!(elevated(Some(0)).is_ok());
        for code in [126, 127] {
            assert!(matches!(elevated(Some(code)), Err(NotInstalled::Refused)));
        }
        for code in [Some(1), None] {
            assert!(matches!(elevated(code), Err(NotInstalled::Failed(_))));
        }
    }

    #[test]
    fn update_state_is_what_the_window_reads() {
        let state = UpdateState::Waiting {
            version: "1.0.0".to_string(),
            busy: Busy::Syncing,
        };
        assert_eq!(
            serde_json::to_value(state).unwrap(),
            serde_json::json!({"state": "waiting", "version": "1.0.0", "busy": "syncing"})
        );
    }
}
