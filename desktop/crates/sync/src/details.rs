//! A detail of the recording never keeps its audio from the server, on the desktop and on the
//! phone: the limits the contract states are respected before sending, and what only the server can
//! refuse (an agenda type deleted meanwhile, a field of a newer server) is left out of the request.

use anyhow::Result;
use serde_json::Value;

use crate::api::{Problem, UploadCreate};
use crate::transport::HttpResponse;

/// The longest `filename` the contract takes, in characters.
const MAX_FILENAME: usize = 255;
/// How many markers the contract takes in one request.
pub const MAX_MARKERS: usize = 1000;
/// The markers' field, which can also go up after the recording exists.
pub const MARKERS: &str = "markers";
/// The file itself: refused, the upload cannot go on.
const FILE_FIELDS: [&str; 3] = ["content_type", "size_bytes", "sha256"];

/// The server refused details of the recording (422 on their fields): the upload can go without
/// them.
#[derive(Debug)]
pub struct DetailsRefused {
    /// By contract field name, as [`UploadCreate::left_out`] takes them.
    pub fields: Vec<String>,
    pub message: String,
}

impl std::fmt::Display for DetailsRefused {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.message)
    }
}

impl std::error::Error for DetailsRefused {}

/// `<stem>.<ext>` within the contract's limit: a long stem is cut, the extension stays.
pub fn fit_filename(stem: &str, ext: &str) -> String {
    let room = MAX_FILENAME.saturating_sub(ext.chars().count() + 1);
    let stem: String = stem.chars().take(room).collect();
    format!("{stem}.{ext}")
}

/// The JSON of the create, without the fields in `left_out`.
pub fn body(create: &UploadCreate) -> Result<Value> {
    let mut body = serde_json::to_value(create)?;
    for field in &create.left_out {
        leave_out(&mut body, field);
    }
    Ok(body)
}

/// The details a 422 refused in `body`. `None` when it names none, or names something the upload
/// cannot go without: the file itself, or a field `body` does not carry.
pub fn refused(response: &HttpResponse, body: &Value) -> Option<Vec<String>> {
    if response.status != 422 {
        return None;
    }
    let problem: Problem = serde_json::from_slice(&response.body).ok()?;
    let mut fields: Vec<String> = Vec::new();
    for error in &problem.errors {
        // `markers[3].note` is the markers.
        let field = error.field.split('[').next().unwrap_or_default();
        if !leave_out(&mut body.clone(), field) {
            return None;
        }
        if !fields.iter().any(|known| known == field) {
            fields.push(field.to_string());
        }
    }
    (!fields.is_empty()).then_some(fields)
}

/// Whether another create of the same file won the race (409 `conflict`): repeated, the request
/// resumes that upload or deduplicates.
pub fn lost_race(response: &HttpResponse) -> bool {
    response.status == 409
        && serde_json::from_slice::<Problem>(&response.body)
            .is_ok_and(|problem| problem.code.as_deref() == Some("conflict"))
}

/// Takes `field` (`title`, `capture.meeting_app`) out of the create; `false` when it has to stay or
/// is not there.
fn leave_out(body: &mut Value, field: &str) -> bool {
    if FILE_FIELDS.contains(&field) {
        return false;
    }
    if field == "filename" {
        return plain_filename(body);
    }
    if field == "recorded_at" {
        // The source of a date that does not go is refused too.
        leave_out(body, "recorded_at_source");
    }
    let (parent, key) = match field.rsplit_once('.') {
        Some((parent, key)) => (
            body.pointer_mut(&format!("/{}", parent.replace('.', "/"))),
            key,
        ),
        None => (Some(body), field),
    };
    parent
        .and_then(Value::as_object_mut)
        .is_some_and(|object| object.remove(key).is_some())
}

/// The contract requires a `filename`: a refused one becomes `recording.<ext>`.
fn plain_filename(body: &mut Value) -> bool {
    let current = body["filename"].as_str().unwrap_or_default();
    let ext = current
        .rsplit_once('.')
        .map(|(_, ext)| ext)
        .filter(|ext| !ext.is_empty() && ext.chars().all(|c| c.is_ascii_alphanumeric()))
        .unwrap_or("ogg");
    let plain = format!("recording.{ext}");
    if current == plain {
        return false;
    }
    body["filename"] = plain.into();
    true
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn create() -> Value {
        json!({
            "filename": "Reunião.mp4", "content_type": "video/mp4", "size_bytes": 1, "sha256": "ab",
            "title": "Visita", "recorded_at": "2026-09-24T17:00:05Z",
            "recorded_at_source": "capture", "markers": [{"client_id": "m1", "at_ms": 1}],
            "capture": {"meeting_app": "teams", "client_version": "eclume-desktop/0.1.0"}
        })
    }

    fn answer(status: u16, fields: &[&str]) -> HttpResponse {
        let errors: Vec<_> = fields
            .iter()
            .map(|field| json!({"field": field, "message": "refused"}))
            .collect();
        HttpResponse {
            status,
            headers: Vec::new(),
            body: serde_json::to_vec(&json!({"code": "validation_failed", "errors": errors}))
                .unwrap(),
        }
    }

    #[test]
    fn only_details_the_request_carries_are_left_out() {
        let body = create();
        let fields = |named: &[&str]| refused(&answer(422, named), &body);
        assert_eq!(fields(&["title"]), Some(vec!["title".to_string()]));
        assert_eq!(
            fields(&["markers[0].note", "markers[0].at_ms", "capture.meeting_app"]),
            Some(vec![
                "markers".to_string(),
                "capture.meeting_app".to_string()
            ])
        );
        for file in ["size_bytes", "sha256", "content_type"] {
            assert_eq!(fields(&[file]), None, "{file}");
            assert_eq!(fields(&["title", file]), None, "title and {file}");
        }
        // A field a newer server requires, a body with no field and another status.
        assert_eq!(fields(&["consent"]), None);
        assert_eq!(fields(&["body"]), None);
        assert_eq!(fields(&[]), None);
        assert_eq!(refused(&answer(403, &["title"]), &body), None);
    }

    #[test]
    fn leaving_a_detail_out_keeps_the_others() {
        let mut body = create();
        assert!(leave_out(&mut body, "capture.meeting_app"));
        assert_eq!(
            body["capture"],
            json!({"client_version": "eclume-desktop/0.1.0"})
        );
        assert!(!leave_out(&mut body, "capture.meeting_app"));
        assert!(leave_out(&mut body, "recorded_at"));
        assert!(body.get("recorded_at_source").is_none());
        assert_eq!(body["title"], "Visita");
        assert!(leave_out(&mut body, "filename"));
        assert_eq!(body["filename"], "recording.mp4");
        assert!(!leave_out(&mut body, "filename"));
    }

    #[test]
    fn filename_is_cut_before_the_extension() {
        assert_eq!(fit_filename("kickoff", "ogg"), "kickoff.ogg");
        let long = fit_filename(&"ã".repeat(300), "webm");
        assert_eq!(long.chars().count(), MAX_FILENAME);
        assert!(long.ends_with("ã.webm"), "{long}");
    }
}
