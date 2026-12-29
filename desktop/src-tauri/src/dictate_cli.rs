//! `--dictate-stdin`: one headless dictation, for a caller that holds the audio itself (the
//! OpenCode plugin, `desktop/opencode-plugin/`). The clip arrives on stdin as `audio/wav`, goes to
//! `POST /api/v1/dictation/transcriptions` with the app's device credential and pinned trust, and the
//! transcription is printed as JSON on stdout (exit 0), or `{"error": "<code>"}` (exit 1), with the
//! HTTP `status` beside the code when the server answered.
//!
//! `--dictate-stdin --warm-up`: no audio at all. The caller runs it when a recording starts, so the
//! server loads the model meanwhile (`POST /api/v1/dictation/warm-up`), and gets `{"model":
//! "<state>"}` or the same `{"error": …}`. It is a second flag because a binary from before it reads
//! only the first: with stdin closed that one answers `empty_audio` and never reaches the network,
//! while an unknown flag alone would open the app's window.
//!
//! It runs before the Tauri builder and the single-instance hand-off, so it never reaches the open
//! app nor opens a window. It starts no logger and writes nothing of the audio or the text anywhere
//! but stdout (`docs/standards/api/dictation.md` §Privacy). Contract:
//! `docs/standards/code/desktop-interface.md` §The OpenCode plugin.

use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};

use eclume_sync::api::{DictationTranscription, DictationWarmUp};
use eclume_sync::pat::Unlock;
use eclume_sync::{Client, PatStore, TrustMode, UploaderConfig};

use crate::account;
use crate::config::{self, Config};
use crate::state::CLIENT_VERSION;

/// The flag that selects this mode.
pub const FLAG: &str = "--dictate-stdin";

/// With [`FLAG`], the flag that warms the model instead of sending a clip; stdin is not read.
const WARM_UP_FLAG: &str = "--warm-up";

/// The server's body ceiling on the dictation path (`server/src/eclume_server/limits.py`).
pub const MAX_AUDIO_BYTES: usize = 10 * 1024 * 1024;

/// The format the plugin captures: 16 kHz mono WAV.
const CONTENT_TYPE: &str = "audio/wav";

/// The app identifier (`tauri.conf.json`), the folder Tauri gives the app under the OS config dir.
const APP_IDENTIFIER: &str = "io.github.holetz.eclume";

/// Whether the process was started for a headless dictation.
pub fn requested(args: &[String]) -> bool {
    args.iter().skip(1).any(|arg| arg == FLAG)
}

fn warm_up_requested(args: &[String]) -> bool {
    args.iter().skip(1).any(|arg| arg == WARM_UP_FLAG)
}

/// Runs the dictation over the process's stdin and stdout, or the warm-up; returns the exit code.
pub fn main() -> i32 {
    let args: Vec<String> = std::env::args().collect();
    let outcome = config_dir()
        .ok_or_else(|| Failure::new("no_config_dir"))
        .and_then(|dir| {
            if warm_up_requested(&args) {
                let (uploader, _) = load_uploader_config(&dir, Unlock::Never)?;
                let client = Client::for_warm_up(&uploader)
                    .map_err(|_| Failure::new("client_unavailable"))?;
                return warm_up(&client).map(|state| warm_up_json(&state));
            }
            let audio = read_clip(io::stdin().lock())?;
            // A person is waiting for this one: a locked keyring may ask for its password.
            let (uploader, web_url) = load_uploader_config(&dir, Unlock::Ask)?;
            transcribe(&uploader, &web_url, audio).map(|text| success_json(&text))
        });
    let (line, code) = match outcome {
        Ok(line) => (line, 0),
        Err(failure) => (failure.json(), 1),
    };
    let mut stdout = io::stdout().lock();
    let written = writeln!(stdout, "{line}").and_then(|()| stdout.flush());
    if written.is_err() {
        return 1;
    }
    code
}

/// Why the dictation did not produce a text: a stable `code` the plugin turns into a message and,
/// when the server answered, the HTTP `status` it judges a code it does not know by.
#[derive(Debug, PartialEq, Eq)]
pub struct Failure {
    pub code: String,
    pub status: Option<u16>,
}

impl Failure {
    fn new(code: impl Into<String>) -> Self {
        Self {
            code: code.into(),
            status: None,
        }
    }

    fn json(&self) -> String {
        let mut line = serde_json::json!({ "error": self.code });
        if let Some(status) = self.status {
            line["status"] = status.into();
        }
        line.to_string()
    }
}

/// The RIFF header's first 12 bytes: `RIFF`, the size of what follows, `WAVE`.
const RIFF_HEADER_BYTES: usize = 12;

/// Reads the clip, refusing above [`MAX_AUDIO_BYTES`] (`audio_too_large`) and an empty one
/// (`empty_audio`) before anything reaches the network. A RIFF/WAVE clip is read up to the length
/// its header declares and no further, so it does not depend on the caller closing stdin. OpenCode
/// closes it once it takes the clip, but drops a `WriteBytes` made before this process has started:
/// the plugin repeats it (`desktop/opencode-plugin/init.js`). Anything else is read to EOF.
fn read_clip(mut reader: impl Read) -> Result<Vec<u8>, Failure> {
    let unreadable = |_| Failure::new("stdin_unreadable");
    let mut audio = Vec::new();
    (&mut reader)
        .take(RIFF_HEADER_BYTES as u64)
        .read_to_end(&mut audio)
        .map_err(unreadable)?;
    let limit = match riff_length(&audio) {
        Some(length) if length > MAX_AUDIO_BYTES => return Err(Failure::new("audio_too_large")),
        Some(length) => length,
        None => MAX_AUDIO_BYTES + 1,
    };
    reader
        .take(limit.saturating_sub(audio.len()) as u64)
        .read_to_end(&mut audio)
        .map_err(unreadable)?;
    if audio.len() > MAX_AUDIO_BYTES {
        return Err(Failure::new("audio_too_large"));
    }
    if audio.is_empty() {
        return Err(Failure::new("empty_audio"));
    }
    Ok(audio)
}

/// The whole length a RIFF/WAVE header declares (its size field plus the 8 bytes before it), or
/// `None` when `header` is not one.
fn riff_length(header: &[u8]) -> Option<usize> {
    if header.len() < RIFF_HEADER_BYTES || &header[0..4] != b"RIFF" || &header[8..12] != b"WAVE" {
        return None;
    }
    let size = u32::from_le_bytes([header[4], header[5], header[6], header[7]]);
    usize::try_from(size).ok()?.checked_add(8)
}

/// The OS config dir Tauri resolves for the app (`app_config_dir`): `$XDG_CONFIG_HOME` or
/// `~/.config` on Linux, `%APPDATA%` on Windows, `~/Library/Application Support` on macOS.
pub(crate) fn config_dir() -> Option<PathBuf> {
    let env = |name: &str| std::env::var_os(name).filter(|value| !value.is_empty());
    let base = if cfg!(target_os = "windows") {
        env("APPDATA").map(PathBuf::from)
    } else if cfg!(target_os = "macos") {
        env("HOME").map(|home| PathBuf::from(home).join("Library/Application Support"))
    } else {
        env("XDG_CONFIG_HOME")
            .map(PathBuf::from)
            .or_else(|| env("HOME").map(|home| PathBuf::from(home).join(".config")))
    }?;
    Some(base.join(APP_IDENTIFIER))
}

/// The same [`UploaderConfig`] `AppState::uploader_config` builds, read without the running app:
/// the config file as it is (never repaired nor rewritten here) and the stored credential. Also
/// returns the web address, the one a pinned CA is checked against.
fn load_uploader_config(
    config_dir: &Path,
    unlock: Unlock,
) -> Result<(UploaderConfig, String), Failure> {
    let config = read_config(&config_dir.join("config.json"))?;
    let pat = PatStore::new(config_dir)
        .load_for(unlock, config.account.is_some())
        .map_err(|_| Failure::new("credential_unreadable"))?
        .map(|(pat, _)| pat);
    let web_env = std::env::var(config::WEB_URL_ENV).ok();
    let uploader = uploader_config(
        config_dir,
        &config,
        pat,
        std::env::var(config::API_URL_ENV).ok(),
        web_env.clone(),
    )?;
    Ok((uploader, config.effective_web_url(web_env)))
}

/// The config file: missing → defaults (no server, so `no_server`); unreadable → refused, never
/// moved aside as the app does at startup.
fn read_config(path: &Path) -> Result<Config, Failure> {
    match std::fs::read_to_string(path) {
        Ok(text) => serde_json::from_str(&text).map_err(|_| Failure::new("config_unreadable")),
        Err(err) if err.kind() == io::ErrorKind::NotFound => Ok(Config::default()),
        Err(_) => Err(Failure::new("config_unreadable")),
    }
}

fn uploader_config(
    config_dir: &Path,
    config: &Config,
    pat: Option<String>,
    api_env: Option<String>,
    web_env: Option<String>,
) -> Result<UploaderConfig, Failure> {
    let pat = pat
        .filter(|pat| !pat.trim().is_empty())
        .ok_or_else(|| Failure::new("not_signed_in"))?;
    let api_url = config.effective_api_url(api_env, web_env);
    if api_url.is_empty() {
        return Err(Failure::new("no_server"));
    }
    Ok(UploaderConfig {
        api_url,
        pat,
        trust: account::trust_for(config_dir, config.ca_path.as_deref()),
        client_version: CLIENT_VERSION.to_string(),
    })
}

/// Sends the clip once (no retry, as [`Client::for_dictation`]). A failure that never reached the
/// server, over a pinned CA, is checked against the served CA: a changed CA is `ca_changed`, the
/// state in which the app stops sync and asks for a new sign-in.
fn transcribe(
    uploader: &UploaderConfig,
    web_url: &str,
    audio: Vec<u8>,
) -> Result<DictationTranscription, Failure> {
    let client = Client::for_dictation(uploader).map_err(|_| Failure::new("client_unavailable"))?;
    dictate(&client, audio).map_err(|failure| {
        if failure.code != "unreachable" {
            return failure;
        }
        match &uploader.trust {
            TrustMode::Pinned(pinned)
                if account::ca_changed(&account::RealNet, web_url, pinned).unwrap_or(false) =>
            {
                Failure::new("ca_changed")
            }
            _ => failure,
        }
    })
}

fn warm_up(client: &Client) -> Result<DictationWarmUp, Failure> {
    client.warm_up_dictation().map_err(|err| refusal(&err))
}

fn warm_up_json(state: &DictationWarmUp) -> String {
    serde_json::json!({ "model": state.model }).to_string()
}

fn dictate(client: &Client, audio: Vec<u8>) -> Result<DictationTranscription, Failure> {
    client
        .dictate(audio, CONTENT_TYPE, None)
        .map_err(|err| refusal(&err))
}

/// A failed call: its stable code is the server problem's `code` when it answered with one,
/// `http_<status>` when it answered without, `unreachable` when no answer came back; the status goes
/// with it whenever there was an answer. Reads the message `eclume_sync::protocol::api_error` builds
/// (`… o servidor respondeu 429 (rate_limited): …`).
fn refusal(err: &anyhow::Error) -> Failure {
    const ANSWERED: &str = "o servidor respondeu ";
    let message = format!("{err:#}");
    let Some(at) = message.find(ANSWERED) else {
        return Failure::new("unreachable");
    };
    let rest = &message[at + ANSWERED.len()..];
    let status: String = rest.chars().take_while(char::is_ascii_digit).collect();
    let after = &rest[status.len()..];
    let code = after
        .strip_prefix(" (")
        .and_then(|tail| tail.split_once(')'))
        .map(|(code, _)| code)
        .filter(|code| {
            !code.is_empty()
                && code
                    .chars()
                    .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_')
        });
    let code = match code {
        Some(code) => code.to_string(),
        None if !status.is_empty() => format!("http_{status}"),
        None => "unreachable".into(),
    };
    Failure {
        code,
        status: status.parse().ok(),
    }
}

/// The transcription as the server returned it, field for field.
fn success_json(transcription: &DictationTranscription) -> String {
    serde_json::json!({
        "text": transcription.text,
        "language": transcription.language,
        "duration_ms": transcription.duration_ms,
        "processing_ms": transcription.processing_ms,
        "template_id": transcription.template_id,
        "rewritten_text": transcription.rewritten_text,
        "rewrite_error": transcription.rewrite_error,
    })
    .to_string()
}

#[cfg(test)]
mod tests {
    use std::sync::{Arc, Mutex};

    use eclume_sync::{HttpRequest, HttpResponse, RetryPolicy, Transport};

    use super::*;

    /// Answers every request with one scripted response and keeps what it was sent.
    struct Scripted {
        response: anyhow::Result<HttpResponse>,
        sent: Mutex<Vec<HttpRequest>>,
    }

    impl Transport for Scripted {
        fn send(&self, request: HttpRequest) -> anyhow::Result<HttpResponse> {
            self.sent.lock().unwrap().push(request);
            match &self.response {
                Ok(response) => Ok(response.clone()),
                Err(err) => Err(anyhow::anyhow!("{err:#}")),
            }
        }
    }

    fn scripted_client(response: anyhow::Result<HttpResponse>) -> (Client, Arc<Scripted>) {
        let transport = Arc::new(Scripted {
            response,
            sent: Mutex::new(Vec::new()),
        });
        let client = Client::new(
            transport.clone(),
            "https://eclume.local:8443",
            "eclp_secret",
            RetryPolicy {
                retries: 0,
                ..RetryPolicy::default()
            },
        )
        .unwrap();
        (client, transport)
    }

    fn answer(status: u16, body: &str) -> anyhow::Result<HttpResponse> {
        Ok(HttpResponse {
            status,
            headers: vec![("content-type".into(), "application/json".into())],
            body: body.as_bytes().to_vec(),
        })
    }

    fn temp_dir(name: &str) -> PathBuf {
        let dir =
            std::env::temp_dir().join(format!("eclume-dictate-cli-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn flag_is_recognised_only_as_an_argument() {
        let args = |list: &[&str]| list.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        assert!(requested(&args(&["eclume", "--dictate-stdin"])));
        assert!(!requested(&args(&["--dictate-stdin"])));
        assert!(!requested(&args(&["eclume", "--dictate-toggle"])));
        assert!(!requested(&args(&["eclume"])));
    }

    #[test]
    fn a_warm_up_still_selects_the_headless_mode_of_an_older_binary() {
        let args = |list: &[&str]| list.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        let warm = args(&["eclume", "--dictate-stdin", "--warm-up"]);
        assert!(requested(&warm) && warm_up_requested(&warm));
        assert!(!warm_up_requested(&args(&["eclume", "--dictate-stdin"])));
        assert!(!requested(&args(&["eclume", "--warm-up"])));
        // That binary, with stdin closed: an error before any request.
        assert_eq!(read_clip(io::empty()).unwrap_err().code, "empty_audio");
    }

    #[test]
    fn a_warm_up_prints_the_state_of_the_model() {
        let (client, transport) = scripted_client(answer(202, r#"{"model":"loading"}"#));
        let state = warm_up(&client).unwrap();
        assert_eq!(warm_up_json(&state), r#"{"model":"loading"}"#);
        let sent = transport.sent.lock().unwrap();
        assert!(sent[0].url.ends_with("/api/v1/dictation/warm-up"));
        assert!(sent[0].body.is_empty());
    }

    #[test]
    fn a_warm_up_of_an_older_server_is_an_error_code() {
        let (client, _) = scripted_client(answer(404, r#"{"code":"not_found"}"#));
        assert_eq!(warm_up(&client).unwrap_err().code, "not_found");
    }

    #[test]
    fn a_clip_over_the_servers_ceiling_is_refused() {
        let over = vec![0u8; MAX_AUDIO_BYTES + 1];
        assert_eq!(
            read_clip(over.as_slice()).unwrap_err().code,
            "audio_too_large"
        );
        let at = vec![1u8; MAX_AUDIO_BYTES];
        assert_eq!(read_clip(at.as_slice()).unwrap().len(), MAX_AUDIO_BYTES);
        assert_eq!(read_clip(&[][..]).unwrap_err().code, "empty_audio");
    }

    /// A WAV of `data` bytes of samples, as the plugin's capture writes it.
    fn wav(data: usize) -> Vec<u8> {
        let mut bytes = Vec::with_capacity(44 + data);
        bytes.extend_from_slice(b"RIFF");
        bytes.extend_from_slice(&((36 + data) as u32).to_le_bytes());
        bytes.extend_from_slice(b"WAVEfmt ");
        bytes.extend_from_slice(&16u32.to_le_bytes());
        bytes.extend_from_slice(&[1, 0, 1, 0]);
        bytes.extend_from_slice(&16_000u32.to_le_bytes());
        bytes.extend_from_slice(&32_000u32.to_le_bytes());
        bytes.extend_from_slice(&[2, 0, 16, 0]);
        bytes.extend_from_slice(b"data");
        bytes.extend_from_slice(&(data as u32).to_le_bytes());
        bytes.resize(44 + data, 7);
        bytes
    }

    /// A stdin its caller never closes: the clip, then a pipe that never ends. Reading past the
    /// clip fails the test instead of blocking it.
    struct OpenStdin {
        clip: io::Cursor<Vec<u8>>,
    }

    impl Read for OpenStdin {
        fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
            match self.clip.read(buf)? {
                0 => panic!("read past the clip: this would block on an open stdin"),
                n => Ok(n),
            }
        }
    }

    #[test]
    fn a_wav_is_read_up_to_its_header_length_without_waiting_for_eof() {
        let clip = wav(96_000);
        let read = read_clip(OpenStdin {
            clip: io::Cursor::new(clip.clone()),
        })
        .unwrap();
        assert_eq!(read, clip);
        // A short one too: the header is read in pieces when the pipe hands it over that way.
        let tiny = wav(2);
        assert_eq!(
            read_clip(OpenStdin {
                clip: io::Cursor::new(tiny.clone())
            })
            .unwrap(),
            tiny
        );
    }

    #[test]
    fn five_minutes_are_read_whole() {
        let clip = wav(300 * 32_000);
        assert_eq!(clip.len(), 9_600_044);
        let read = read_clip(OpenStdin {
            clip: io::Cursor::new(clip.clone()),
        })
        .unwrap();
        assert!(read == clip);
    }

    #[test]
    fn a_wav_header_over_the_ceiling_is_refused_before_its_body() {
        let mut header = wav(0);
        header[4..8].copy_from_slice(&(MAX_AUDIO_BYTES as u32).to_le_bytes());
        assert_eq!(
            read_clip(OpenStdin {
                clip: io::Cursor::new(header[..12].to_vec())
            })
            .unwrap_err()
            .code,
            "audio_too_large"
        );
    }

    #[test]
    fn a_truncated_wav_and_other_audio_are_read_to_eof() {
        let mut short = wav(1_000);
        short.truncate(500);
        assert_eq!(read_clip(short.as_slice()).unwrap(), short);
        let other = b"OggS not a wav".to_vec();
        assert_eq!(read_clip(other.as_slice()).unwrap(), other);
        assert_eq!(riff_length(&wav(10)), Some(54));
        assert_eq!(riff_length(b"RIFF\0\0\0\0AVI "), None);
        assert_eq!(riff_length(b"RIFF"), None);
    }

    #[test]
    fn without_a_credential_it_is_not_signed_in() {
        let dir = temp_dir("pat");
        let config = Config {
            web_url: "https://eclume.local:8443".into(),
            ..Config::default()
        };
        let failure = uploader_config(&dir, &config, None, None, None).unwrap_err();
        assert_eq!(failure.code, "not_signed_in");
        let failure = uploader_config(&dir, &config, Some("  ".into()), None, None).unwrap_err();
        assert_eq!(failure.code, "not_signed_in");
    }

    #[test]
    fn without_a_server_it_has_nowhere_to_send() {
        let dir = temp_dir("server");
        let config = Config {
            web_url: String::new(),
            api_url: None,
            ..Config::default()
        };
        let failure =
            uploader_config(&dir, &config, Some("eclp_x".into()), None, None).unwrap_err();
        assert_eq!(failure.code, "no_server");
    }

    #[test]
    fn the_config_is_the_apps() {
        let dir = temp_dir("config");
        let config = Config {
            web_url: "https://eclume.local:8443".into(),
            ..Config::default()
        };
        let uploader = uploader_config(&dir, &config, Some("eclp_x".into()), None, None).unwrap();
        assert_eq!(uploader.pat, "eclp_x");
        assert_eq!(uploader.api_url, config.effective_api_url(None, None));
        assert_eq!(uploader.client_version, CLIENT_VERSION);
    }

    #[test]
    fn a_missing_config_is_the_default_and_a_broken_one_is_refused() {
        let dir = temp_dir("read");
        let path = dir.join("config.json");
        assert_eq!(read_config(&path).unwrap(), Config::default());
        std::fs::write(&path, "{not json").unwrap();
        assert_eq!(read_config(&path).unwrap_err().code, "config_unreadable");
        // Never moved aside: the app's own startup decides what to do with it.
        assert!(path.exists());
    }

    #[test]
    fn success_prints_the_transcription_json() {
        let (client, transport) = scripted_client(answer(
            200,
            r#"{"text":"olá mundo","language":"pt","duration_ms":1200,"processing_ms":300,
                "template_id":null,"rewritten_text":null,"rewrite_error":null}"#,
        ));
        let transcription = dictate(&client, b"RIFF".to_vec()).unwrap();
        let printed: serde_json::Value =
            serde_json::from_str(&success_json(&transcription)).unwrap();
        assert_eq!(printed["text"], "olá mundo");
        assert_eq!(printed["language"], "pt");
        assert_eq!(printed["duration_ms"], 1200);
        assert!(printed["rewrite_error"].is_null());

        let sent = transport.sent.lock().unwrap();
        assert_eq!(sent.len(), 1, "one request, no retry");
        assert!(sent[0].url.ends_with("/api/v1/dictation/transcriptions"));
        assert!(
            sent[0]
                .headers
                .iter()
                .any(|(name, value)| name.eq_ignore_ascii_case("content-type")
                    && value == "audio/wav")
        );
    }

    #[test]
    fn the_server_problem_code_becomes_the_error() {
        let (client, _) = scripted_client(answer(
            429,
            r#"{"title":"Too Many Requests","code":"rate_limited","detail":"wait"}"#,
        ));
        let failure = dictate(&client, b"RIFF".to_vec()).unwrap_err();
        assert_eq!(failure.code, "rate_limited");
        assert_eq!(failure.json(), r#"{"error":"rate_limited","status":429}"#);

        let (client, _) = scripted_client(answer(413, r#"{"code":"audio_too_long"}"#));
        assert_eq!(
            dictate(&client, b"RIFF".to_vec()).unwrap_err().code,
            "audio_too_long"
        );
        let (client, _) = scripted_client(answer(502, "<html>bad gateway</html>"));
        assert_eq!(
            dictate(&client, b"RIFF".to_vec()).unwrap_err().code,
            "http_502"
        );
        let (client, _) = scripted_client(Err(anyhow::anyhow!("connection refused")));
        assert_eq!(
            dictate(&client, b"RIFF".to_vec()).unwrap_err().code,
            "unreachable"
        );
    }

    #[test]
    fn a_server_refusal_carries_its_status() {
        for (status, body, code) in [
            (404, r#"{"code":"not_found"}"#, "not_found"),
            (
                403,
                r#"{"code":"insufficient_scope"}"#,
                "insufficient_scope",
            ),
            (422, r#"{"code":"validation_failed"}"#, "validation_failed"),
            (503, "<html>unavailable</html>", "http_503"),
        ] {
            let (client, _) = scripted_client(answer(status, body));
            let failure = dictate(&client, b"RIFF".to_vec()).unwrap_err();
            assert_eq!(
                (failure.code.as_str(), failure.status),
                (code, Some(status))
            );
        }
        let (client, _) = scripted_client(Err(anyhow::anyhow!("connection refused")));
        let failure = dictate(&client, b"RIFF".to_vec()).unwrap_err();
        assert_eq!(failure.json(), r#"{"error":"unreachable"}"#);
    }

    #[test]
    fn no_error_carries_the_text_or_the_server_detail() {
        let (client, _) = scripted_client(answer(
            422,
            r#"{"code":"audio_unreadable","detail":"segredo falado"}"#,
        ));
        let failure = dictate(&client, b"RIFF".to_vec()).unwrap_err();
        assert!(!failure.json().contains("segredo"));
    }

    #[test]
    fn the_identifier_is_the_apps() {
        let conf = include_str!("../tauri.conf.json");
        assert!(conf.contains(&format!("\"identifier\": \"{APP_IDENTIFIER}\"")));
    }
}
