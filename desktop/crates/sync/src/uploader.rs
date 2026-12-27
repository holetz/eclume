//! `HttpUploader`: the real `Uploader` implementation from `eclume-recorder`. Computes `sha256`
//! once, saves it and the active upload in the queue (for resuming) and uploads through [`Client`].

use std::fs::File;
use std::io::Read;
use std::path::Path;
use std::sync::{Arc, Mutex, MutexGuard};

use anyhow::{anyhow, Context, Result};
use eclume_recorder::{Kind, Marker, Queue, QueuedRecording, Source, Uploader};
use jiff::{tz::TimeZone, Timestamp};
use sha2::{Digest, Sha256};

use crate::api::{Capture, MarkerInput, UploadCreate};
use crate::details::{self, DetailsRefused, MARKERS, MAX_MARKERS};
use crate::protocol::Client;
use crate::transport::TrustMode;

/// The longest device name the markers' route takes, in characters.
const MAX_DEVICE_NAME: usize = 200;

/// The file type the desktop records (Ogg/Opus mono 16 kHz), used for rows without `content_type`.
pub const CONTENT_TYPE: &str = "audio/ogg; codecs=opus";

/// What the uploader needs to know beyond the queue.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct UploaderConfig {
    /// API address (`https://host:8443`), without `/api/v1`.
    pub api_url: String,
    pub pat: String,
    /// What TLS trusts: the pinned CA (`Pinned`), a manually chosen CA or none (`PlatformPlus`).
    pub trust: TrustMode,
    /// `eclume-desktop/<version>`.
    pub client_version: String,
}

pub struct HttpUploader {
    client: Client,
    queue: Arc<Mutex<Queue>>,
    client_version: String,
    device_name: Option<String>,
    language: Option<String>,
}

impl HttpUploader {
    pub fn new(config: &UploaderConfig, queue: Arc<Mutex<Queue>>) -> Result<Self> {
        let client = Client::from_config(config)?;
        Ok(Self::from_client(client, queue, &config.client_version))
    }

    /// Uses an existing client (custom transport: the phone's pinned CA, or tests).
    pub fn from_client(client: Client, queue: Arc<Mutex<Queue>>, client_version: &str) -> Self {
        Self {
            client,
            queue,
            client_version: client_version.to_string(),
            device_name: Some(crate::device_name()),
            language: None,
        }
    }

    /// Changes `capture.device_name` (the device model on the phone).
    pub fn with_device_name(mut self, device_name: impl Into<String>) -> Self {
        self.device_name = Some(device_name.into());
        self
    }

    /// The device's transcript language, for recordings without their own language; `None` leaves
    /// the account's language.
    pub fn with_language(mut self, language: Option<String>) -> Self {
        self.language = language;
        self
    }

    fn lock(&self) -> Result<MutexGuard<'_, Queue>> {
        self.queue
            .lock()
            .map_err(|_| anyhow!("a fila ficou envenenada por um pânico"))
    }

    fn create_request(
        &self,
        recording: &QueuedRecording,
        markers: &[Marker],
        size: u64,
        sha256: String,
    ) -> UploadCreate {
        UploadCreate {
            filename: filename(recording),
            content_type: recording
                .content_type
                .clone()
                .unwrap_or_else(|| CONTENT_TYPE.to_string()),
            size_bytes: size,
            sha256,
            title: recording.title.clone(),
            recorded_at: Timestamp::from_second(recording.started_at.div_euclid(1000))
                .ok()
                .map(|at| at.to_string()),
            recorded_at_source: recording.recorded_at_source,
            kind: recording.kind,
            agenda_type_id: recording.agenda_type_id.clone(),
            // The others go up after the recording exists ([`HttpUploader::send_rest`]).
            markers: marker_inputs(markers.iter().take(MAX_MARKERS)),
            duration_ms: recording.duration_ms.and_then(|ms| u64::try_from(ms).ok()),
            // The recording's language, otherwise the device's; with neither, the server account's
            // applies.
            language: recording.language.clone().or_else(|| self.language.clone()),
            source: recording.source,
            capture: Capture {
                meeting_app: recording.meeting_app.clone(),
                device_name: self.device_name.clone(),
                client_version: self.client_version.clone(),
            },
            left_out: recording.left_out.clone(),
        }
    }

    /// Sends the markers the create did not carry, those past its limit or all of them when it had
    /// to leave them out, and keeps on the row whether they arrived.
    fn send_rest(
        &self,
        recording: &QueuedRecording,
        recording_id: &str,
        markers: &[Marker],
        left_out: &[String],
    ) -> Result<()> {
        let refused = left_out.iter().any(|field| field == MARKERS);
        let sent = if refused { 0 } else { MAX_MARKERS };
        if markers.len() <= sent {
            return Ok(());
        }
        let rest = marker_inputs(markers.iter().skip(sent));
        let device: Option<String> = self
            .device_name
            .as_ref()
            .map(|name| name.chars().take(MAX_DEVICE_NAME).collect());
        let arrived = self
            .client
            .send_markers(recording_id, &rest, device.as_deref())?;
        // The row already says it: carried and none refused, or left out and refused again.
        if arrived != refused {
            return Ok(());
        }
        let mut left_out: Vec<String> = left_out
            .iter()
            .filter(|field| *field != MARKERS)
            .cloned()
            .collect();
        if !arrived {
            left_out.push(MARKERS.to_string());
        }
        self.lock()?.set_left_out(&recording.id, &left_out)
    }
}

fn marker_inputs<'a>(markers: impl Iterator<Item = &'a Marker>) -> Vec<MarkerInput> {
    markers
        .map(|marker| MarkerInput {
            client_id: marker.client_id.clone(),
            at_ms: u64::try_from(marker.at_ms).unwrap_or(0),
            note: marker.note.clone(),
        })
        .collect()
}

impl Uploader for HttpUploader {
    fn upload(&self, recording: &QueuedRecording) -> Result<String> {
        let size = std::fs::metadata(&recording.path)
            .with_context(|| format!("falha ao ler {}", recording.path.display()))?
            .len();
        let sha256 = match &recording.sha256 {
            Some(sha256) => sha256.clone(),
            None => {
                let sha256 = sha256_file(&recording.path)?;
                self.lock()?.set_upload_state(
                    &recording.id,
                    recording.upload_id.as_deref(),
                    Some(&sha256),
                )?;
                sha256
            }
        };
        let markers = self.lock()?.markers(&recording.id)?;
        let mut create = self.create_request(recording, &markers, size, sha256.clone());
        let mut save_upload_id = |upload_id: Option<&str>| {
            self.lock()?
                .set_upload_state(&recording.id, upload_id, Some(&sha256))
        };
        let resume = recording.upload_id.as_deref();
        let first = self
            .client
            .upload(&recording.path, &create, resume, &mut save_upload_id);
        let uploaded = match first {
            Err(err) => {
                let Some(refused) = err.downcast_ref::<DetailsRefused>() else {
                    return Err(err);
                };
                log::warn!("recording {} goes without details: {err:#}", recording.id);
                create.left_out.extend(refused.fields.iter().cloned());
                // On the row before the upload: the next attempt starts without them.
                self.lock()?.set_left_out(&recording.id, &create.left_out)?;
                self.client
                    .upload(&recording.path, &create, None, &mut save_upload_id)?
            }
            Ok(uploaded) => uploaded,
        };
        if uploaded.deduplicated {
            log::info!(
                "recording {} was already on the server ({})",
                recording.id,
                uploaded.recording_id
            );
        }
        self.send_rest(
            recording,
            &uploaded.recording_id,
            &markers,
            &create.left_out,
        )?;
        Ok(uploaded.recording_id)
    }
}

/// The name from which the server derives the title. An import uses the original name, cut to what
/// the contract takes, with the uploaded file's extension (`kickoff-guion.ogg`); an app recording
/// uses `2026-09-24 14-00 Teams.ogg` or `2026-09-26 10-42 nota.ogg`, in local time, as the browser
/// names it.
pub fn filename(recording: &QueuedRecording) -> String {
    if let (Source::Upload, Some(name)) = (recording.source, &recording.original_name) {
        let ext = recording
            .path
            .extension()
            .and_then(|ext| ext.to_str())
            .unwrap_or("ogg");
        return details::fit_filename(name, ext);
    }
    let when = Timestamp::from_millisecond(recording.started_at)
        .ok()
        .map_or_else(
            || recording.id.clone(),
            |at| {
                at.to_zoned(TimeZone::system())
                    .strftime("%Y-%m-%d %H-%M")
                    .to_string()
            },
        );
    let what = match (recording.kind, recording.meeting_app.as_deref()) {
        (Kind::Note, _) => "nota",
        (_, Some("teams")) => "Teams",
        (_, Some("meet")) => "Meet",
        (_, Some("zoom")) => "Zoom",
        (_, Some(_)) => "reunião",
        (_, None) => "gravação",
    };
    format!("{when} {what}.ogg")
}

/// SHA-256 of the whole file, in lowercase hex, read in blocks.
pub fn sha256_file(path: &Path) -> Result<String> {
    let mut file =
        File::open(path).with_context(|| format!("falha ao abrir {}", path.display()))?;
    let mut hasher = Sha256::new();
    let mut buffer = vec![0; 64 * 1024];
    loop {
        let read = file.read(&mut buffer)?;
        if read == 0 {
            break;
        }
        hasher.update(&buffer[..read]);
    }
    Ok(format!("{:x}", hasher.finalize()))
}

#[cfg(test)]
mod tests {
    use eclume_recorder::{NewImport, RecordedAtSource};

    use super::*;
    use crate::protocol::script::{json, Script};
    use crate::protocol::RetryPolicy;
    use crate::transport::{Transport, UreqTransport};

    fn recording(meeting_app: Option<&str>) -> QueuedRecording {
        let queue = recorded_queue();
        if let Some(app) = meeting_app {
            queue.set_meeting_app("g1", app).unwrap();
        }
        queue.get("g1").unwrap().unwrap()
    }

    fn recorded_queue() -> Queue {
        let queue = Queue::open_in_memory().unwrap();
        queue
            .begin("g1", Path::new("/tmp/g1.ogg.part"), 1_758_733_205_000)
            .unwrap();
        queue
            .finish(
                "g1",
                Path::new("/tmp/g1.ogg"),
                1_758_733_265_000,
                60_000,
                10,
            )
            .unwrap();
        queue
    }

    fn imported(path: &str, content_type: Option<&str>) -> QueuedRecording {
        let queue = Queue::open_in_memory().unwrap();
        queue
            .begin_import(&NewImport {
                id: "i1",
                path: Path::new(path),
                recorded_at: 1_758_733_205_000,
                recorded_at_source: RecordedAtSource::FileMetadata,
                original_name: "kickoff-guion",
                content_type,
                duration_ms: 2_820_000,
                bytes: 10,
            })
            .unwrap();
        queue.get("i1").unwrap().unwrap()
    }

    fn uploader() -> HttpUploader {
        let queue = Arc::new(Mutex::new(Queue::open_in_memory().unwrap()));
        let client = Client::new(
            Arc::new(UreqTransport::new(None, "eclume-desktop/0.1.0").unwrap()),
            "https://eclume.test",
            "eclp_x",
            RetryPolicy::default(),
        )
        .unwrap();
        HttpUploader::from_client(client, queue, "eclume-desktop/0.1.0")
    }

    #[test]
    fn file_sha256() {
        let path = std::env::temp_dir().join(format!("eclume-sha-{}", std::process::id()));
        std::fs::write(&path, b"abc").unwrap();
        assert_eq!(
            sha256_file(&path).unwrap(),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
        std::fs::remove_file(path).unwrap();
    }

    #[test]
    fn filename_tells_when_and_which_meeting() {
        let teams = filename(&recording(Some("teams")));
        assert!(teams.ends_with(" Teams.ogg"), "{teams}");
        assert!(teams.starts_with("2025-09-2"), "{teams}");
        assert!(filename(&recording(Some("other"))).ends_with(" reunião.ogg"));
        assert!(filename(&recording(None)).ends_with(" gravação.ogg"));
    }

    #[test]
    fn voice_note_and_import_filename() {
        let queue = recorded_queue();
        queue.set_kind("g1", Kind::Note).unwrap();
        let note = filename(&queue.get("g1").unwrap().unwrap());
        assert!(note.ends_with(" nota.ogg"), "{note}");
        assert!(note.starts_with("2025-09-2"), "{note}");
        assert_eq!(
            filename(&imported("/tmp/i1.ogg", None)),
            "kickoff-guion.ogg"
        );
        assert_eq!(
            filename(&imported("/tmp/i1.avi", Some("video/x-msvideo"))),
            "kickoff-guion.avi"
        );
    }

    #[test]
    fn upload_request_follows_contract() {
        let uploader = uploader();
        let create = uploader.create_request(&recording(Some("meet")), &[], 10, "ab".into());
        let json = serde_json::to_value(&create).unwrap();
        assert_eq!(json["recorded_at"], "2025-09-24T17:00:05Z");
        assert_eq!(json["recorded_at_source"], "capture");
        assert_eq!(json["kind"], "meeting");
        assert!(json.get("markers").is_none());
        assert_eq!(json["duration_ms"], 60_000);
        assert_eq!(json["content_type"], CONTENT_TYPE);
        assert_eq!(json["source"], "desktop");
        assert_eq!(json["capture"]["meeting_app"], "meet");
        assert_eq!(json["capture"]["client_version"], "eclume-desktop/0.1.0");
        assert!(json.get("title").is_none());
        assert!(json.get("agenda_type_id").is_none());
        let manual = uploader.create_request(&recording(None), &[], 10, "ab".into());
        let json = serde_json::to_value(&manual).unwrap();
        assert!(json["capture"].get("meeting_app").is_none());
    }

    #[test]
    fn mobile_request_includes_source_title_type_and_device() {
        let queue = recorded_queue();
        queue.set_source("g1", Source::Mobile).unwrap();
        queue
            .save_details(
                "g1",
                Some("Visita ao cliente"),
                Some("7c0e2f7a-1b2c-4d5e-8f90-a1b2c3d4e5f6"),
                None,
            )
            .unwrap();
        let marker = queue.add_marker("g1", 42_000, Some("prazo")).unwrap();
        let uploader = uploader().with_device_name("Pixel 8");
        let create = uploader.create_request(
            &queue.get("g1").unwrap().unwrap(),
            &queue.markers("g1").unwrap(),
            10,
            "ab".into(),
        );
        let json = serde_json::to_value(&create).unwrap();
        assert_eq!(json["source"], "mobile");
        assert_eq!(json["recorded_at_source"], "capture");
        assert_eq!(json["title"], "Visita ao cliente");
        assert_eq!(
            json["agenda_type_id"],
            "7c0e2f7a-1b2c-4d5e-8f90-a1b2c3d4e5f6"
        );
        assert_eq!(json["markers"][0]["client_id"], marker.client_id);
        assert_eq!(json["capture"]["device_name"], "Pixel 8");
        assert!(
            json.get("language").is_none(),
            "without a language, the server language applies"
        );

        let create = uploader.with_language(Some("es".into())).create_request(
            &queue.get("g1").unwrap().unwrap(),
            &[],
            10,
            "ab".into(),
        );
        assert_eq!(serde_json::to_value(&create).unwrap()["language"], "es");

        // The language chosen for the recording overrides the device's.
        queue.save_details("g1", None, None, Some("auto")).unwrap();
        let create = self::uploader()
            .with_language(Some("es".into()))
            .create_request(&queue.get("g1").unwrap().unwrap(), &[], 10, "ab".into());
        assert_eq!(serde_json::to_value(&create).unwrap()["language"], "auto");
    }

    #[test]
    fn voice_note_request_includes_markers() {
        let queue = recorded_queue();
        queue.set_kind("g1", Kind::Note).unwrap();
        let without_note = queue.add_marker("g1", 12_000, None).unwrap();
        let with_note = queue.add_marker("g1", 3_000, Some("decisão")).unwrap();
        let markers = queue.markers("g1").unwrap();
        let create = uploader().create_request(
            &queue.get("g1").unwrap().unwrap(),
            &markers,
            10,
            "ab".into(),
        );
        let json = serde_json::to_value(&create).unwrap();
        assert_eq!(json["kind"], "note");
        assert_eq!(
            json["markers"],
            serde_json::json!([
                {"client_id": with_note.client_id, "at_ms": 3_000, "note": "decisão"},
                {"client_id": without_note.client_id, "at_ms": 12_000},
            ])
        );
    }

    #[test]
    fn import_request_includes_source_and_type_from_row() {
        let uploader = uploader();
        let copied = imported("/tmp/i1.avi", Some("video/x-msvideo"));
        let json =
            serde_json::to_value(uploader.create_request(&copied, &[], 10, "ab".into())).unwrap();
        assert_eq!(json["source"], "upload");
        assert_eq!(json["kind"], "meeting");
        assert_eq!(json["recorded_at_source"], "file_metadata");
        assert_eq!(json["recorded_at"], "2025-09-24T17:00:05Z");
        assert_eq!(json["content_type"], "video/x-msvideo");
        assert_eq!(json["filename"], "kickoff-guion.avi");
        assert_eq!(json["capture"]["client_version"], "eclume-desktop/0.1.0");
        let converted = imported("/tmp/i1.ogg", None);
        let json = serde_json::to_value(uploader.create_request(&converted, &[], 10, "ab".into()))
            .unwrap();
        assert_eq!(json["content_type"], CONTENT_TYPE);
    }

    /// A queue with the finished recording `g1` over a real file.
    fn queue_on_disk(name: &str) -> (Arc<Mutex<Queue>>, std::path::PathBuf) {
        let path = std::env::temp_dir().join(format!("eclume-{name}-{}.ogg", std::process::id()));
        std::fs::write(&path, b"audio").unwrap();
        let queue = Queue::open_in_memory().unwrap();
        queue
            .begin("g1", &path.with_extension("part"), 1_758_733_205_000)
            .unwrap();
        queue
            .finish("g1", &path, 1_758_733_265_000, 60_000, 5)
            .unwrap();
        (Arc::new(Mutex::new(queue)), path)
    }

    /// The uploader of `queue` over the scripted transport, without waiting between retries.
    fn scripted(queue: &Arc<Mutex<Queue>>, script: Script) -> (HttpUploader, Arc<Script>) {
        let script = Arc::new(script);
        let retry = RetryPolicy {
            sleep: Arc::new(|_| ()),
            ..RetryPolicy::default()
        };
        let transport = Arc::clone(&script) as Arc<dyn Transport>;
        let client = Client::new(transport, "https://eclume.test", "eclp_x", retry).unwrap();
        let uploader = HttpUploader::from_client(client, Arc::clone(queue), "eclume-desktop/0.1.0");
        (uploader, script)
    }

    fn upload(uploader: &HttpUploader, queue: &Mutex<Queue>) -> Result<String> {
        let recording = queue.lock().unwrap().get("g1").unwrap().unwrap();
        uploader.upload(&recording)
    }

    fn body(script: &Script, request: usize) -> serde_json::Value {
        serde_json::from_slice(&script.seen()[request].body).unwrap()
    }

    /// The server's 422 naming `fields`.
    fn refusing(fields: &[&str]) -> Result<crate::HttpResponse> {
        let errors: Vec<_> = fields
            .iter()
            .map(|field| serde_json::json!({"field": field, "message": "refused"}))
            .collect();
        json(
            422,
            serde_json::json!({"title": "Invalid data", "status": 422, "code": "validation_failed",
                               "errors": errors}),
        )
    }

    fn left_out(queue: &Mutex<Queue>) -> Vec<String> {
        queue.lock().unwrap().get("g1").unwrap().unwrap().left_out
    }

    /// The server's answer to a file it already has: the shortest way to a confirmed recording.
    fn deduplicated() -> Result<crate::HttpResponse> {
        json(
            200,
            serde_json::json!({"id": "up-1", "status": "deduplicated", "part_size": 5,
                               "part_count": 0, "recording_id": "rec-1"}),
        )
    }

    #[test]
    fn agenda_type_deleted_meanwhile_does_not_hold_the_recording() {
        let (queue, path) = queue_on_disk("agenda-type");
        queue
            .lock()
            .unwrap()
            .save_details("g1", Some("Visita"), Some("7c0e2f7a"), None)
            .unwrap();
        let (uploader, script) = scripted(
            &queue,
            Script::default()
                .expect("POST /api/v1/uploads", refusing(&["agenda_type_id"]))
                .expect("POST /api/v1/uploads", deduplicated()),
        );
        assert_eq!(upload(&uploader, &queue).unwrap(), "rec-1");
        assert_eq!(body(&script, 0)["agenda_type_id"], "7c0e2f7a");
        let resent = body(&script, 1);
        assert!(resent.get("agenda_type_id").is_none(), "{resent}");
        assert_eq!(resent["title"], "Visita");
        assert_eq!(left_out(&queue), ["agenda_type_id"]);
        std::fs::remove_file(path).unwrap();
    }

    /// One resend per attempt; the next attempt starts without what was refused before, so a second
    /// refused field does not stop the recording either.
    #[test]
    fn second_refused_detail_goes_out_on_the_next_attempt() {
        let (queue, path) = queue_on_disk("two-details");
        queue
            .lock()
            .unwrap()
            .save_details("g1", Some("Visita"), Some("7c0e2f7a"), Some("pt"))
            .unwrap();
        let (uploader, script) = scripted(
            &queue,
            Script::default()
                .expect("POST /api/v1/uploads", refusing(&["language"]))
                .expect("POST /api/v1/uploads", refusing(&["agenda_type_id"]))
                .expect("POST /api/v1/uploads", refusing(&["agenda_type_id"]))
                .expect("POST /api/v1/uploads", deduplicated()),
        );
        assert!(upload(&uploader, &queue).is_err());
        assert_eq!(left_out(&queue), ["language"]);
        assert_eq!(upload(&uploader, &queue).unwrap(), "rec-1");
        assert!(body(&script, 2).get("language").is_none());
        assert_eq!(left_out(&queue), ["language", "agenda_type_id"]);
        std::fs::remove_file(path).unwrap();
    }

    #[test]
    fn refusal_of_the_file_itself_stays_a_failure() {
        let (queue, path) = queue_on_disk("file-field");
        let (uploader, script) = scripted(
            &queue,
            Script::default().expect("POST /api/v1/uploads", refusing(&["title", "size_bytes"])),
        );
        let err = upload(&uploader, &queue).unwrap_err();
        assert!(format!("{err:#}").contains("422"), "{err:#}");
        assert_eq!(script.seen().len(), 1);
        assert!(left_out(&queue).is_empty());
        std::fs::remove_file(path).unwrap();
    }

    #[test]
    fn long_original_name_fits_the_contract_and_keeps_the_extension() {
        let queue = Queue::open_in_memory().unwrap();
        queue
            .begin_import(&NewImport {
                id: "i1",
                path: Path::new("/tmp/i1.mp4"),
                recorded_at: 1_758_733_205_000,
                recorded_at_source: RecordedAtSource::User,
                original_name: &"é".repeat(254),
                content_type: Some("video/mp4"),
                duration_ms: 1_000,
                bytes: 10,
            })
            .unwrap();
        let name = filename(&queue.get("i1").unwrap().unwrap());
        assert_eq!(name.chars().count(), 255);
        assert_eq!(name, format!("{}.mp4", "é".repeat(251)));
    }

    #[test]
    fn markers_past_the_limit_go_up_after_the_recording_exists() {
        let (queue, path) = queue_on_disk("markers");
        for at in 0..1_001 {
            queue.lock().unwrap().add_marker("g1", at, None).unwrap();
        }
        let (uploader, script) = scripted(
            &queue,
            Script::default()
                .expect("POST /api/v1/uploads", deduplicated())
                .expect(
                    "POST /api/v1/recordings/rec-1/markers",
                    json(200, serde_json::json!({"items": []})),
                ),
        );
        assert_eq!(upload(&uploader, &queue).unwrap(), "rec-1");
        assert_eq!(body(&script, 0)["markers"].as_array().unwrap().len(), 1_000);
        let rest = body(&script, 1);
        assert_eq!(rest["markers"].as_array().unwrap().len(), 1);
        assert_eq!(rest["markers"][0]["at_ms"], 1_000);
        assert!(left_out(&queue).is_empty());
        std::fs::remove_file(path).unwrap();
    }

    /// Markers the create could not carry still go up by their own route; only what that one refuses
    /// too is told, and what fails for a moment keeps the recording in the queue.
    #[test]
    fn refused_markers_are_tried_on_the_recording() {
        const ROUTE: &str = "POST /api/v1/recordings/rec-1/markers";
        let (queue, path) = queue_on_disk("refused-markers");
        queue
            .lock()
            .unwrap()
            .add_marker("g1", 7, Some("prazo"))
            .unwrap();
        let stored = || json(200, serde_json::json!({"items": []}));
        let (uploader, script) = scripted(
            &queue,
            Script::default()
                .expect("POST /api/v1/uploads", refusing(&["markers[0].note"]))
                .expect("POST /api/v1/uploads", deduplicated())
                .expect(ROUTE, refusing(&["markers[0].note"]))
                .expect("POST /api/v1/uploads", deduplicated())
                .expect(ROUTE, json(401, serde_json::json!({})))
                .expect("POST /api/v1/uploads", deduplicated())
                .expect(ROUTE, stored()),
        );
        assert_eq!(upload(&uploader, &queue).unwrap(), "rec-1");
        assert!(body(&script, 1).get("markers").is_none());
        assert_eq!(body(&script, 2)["markers"][0]["note"], "prazo");
        assert_eq!(left_out(&queue), ["markers"]);

        assert!(upload(&uploader, &queue).is_err());
        assert_eq!(left_out(&queue), ["markers"]);

        assert_eq!(upload(&uploader, &queue).unwrap(), "rec-1");
        assert!(left_out(&queue).is_empty());
        std::fs::remove_file(path).unwrap();
    }
}
