//! Signals observed at an instant and their classification as "meeting in which app".
//!
//! Everything here is pure: actual signal collection lives in `platform`, and tests construct
//! [`Snapshot`] by hand.

use serde::{Deserialize, Serialize};

/// A process using the mic.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct AudioClient {
    /// Stable identifier: binary, executable path or bundle id.
    pub id: String,
    /// Readable name, when the OS provides one.
    pub name: String,
    pub pid: Option<u32>,
}

impl AudioClient {
    pub fn new(id: impl Into<String>, name: impl Into<String>) -> Self {
        Self {
            id: id.into(),
            name: name.into(),
            pid: None,
        }
    }

    /// Lowercase `id` and `name` in a single string, for substring matching.
    fn haystack(&self) -> String {
        format!("{} {}", self.id, self.name).to_lowercase()
    }
}

/// What OS signals show at an instant.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Snapshot {
    /// Identified processes using the mic.
    pub mic_users: Vec<AudioClient>,
    /// The mic is in use by someone the OS did not identify (device state only).
    pub mic_busy: bool,
    /// Names of running processes.
    pub processes: Vec<String>,
    /// Top-level window titles (empty where the OS does not allow reading them).
    pub window_titles: Vec<String>,
}

/// A signal source, queried periodically.
pub trait SignalSource: Send {
    fn snapshot(&mut self) -> anyhow::Result<Snapshot>;
}

/// The app of a detected meeting; the key for per-app policies.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum AppKey {
    Teams,
    Zoom,
    Meet,
    Webex,
    Slack,
    Whatsapp,
    /// Browser using the mic, without a window title identifying the meeting.
    Navegador,
    /// Mic in use by an app that is not a known meeting app.
    Outro,
}

impl AppKey {
    pub const ALL: [Self; 8] = [
        Self::Teams,
        Self::Zoom,
        Self::Meet,
        Self::Webex,
        Self::Slack,
        Self::Whatsapp,
        Self::Navegador,
        Self::Outro,
    ];

    pub fn as_str(self) -> &'static str {
        match self {
            Self::Teams => "teams",
            Self::Zoom => "zoom",
            Self::Meet => "meet",
            Self::Webex => "webex",
            Self::Slack => "slack",
            Self::Whatsapp => "whatsapp",
            Self::Navegador => "navegador",
            Self::Outro => "outro",
        }
    }

    pub fn parse(value: &str) -> Option<Self> {
        Self::ALL.into_iter().find(|key| key.as_str() == value)
    }

    /// Name shown in the tray, notifications and window.
    pub fn label(self) -> &'static str {
        match self {
            Self::Teams => "Microsoft Teams",
            Self::Zoom => "Zoom",
            Self::Meet => "Google Meet",
            Self::Webex => "Webex",
            Self::Slack => "Slack",
            Self::Whatsapp => "WhatsApp",
            Self::Navegador => "navegador",
            Self::Outro => "outro app",
        }
    }

    /// Value of `capture.meeting_app` in contract v1 (`teams`, `meet`, `zoom` or `other`).
    pub fn meeting_app(self) -> &'static str {
        match self {
            Self::Teams => "teams",
            Self::Meet => "meet",
            Self::Zoom => "zoom",
            Self::Webex | Self::Slack | Self::Whatsapp | Self::Navegador | Self::Outro => "other",
        }
    }
}

/// Meeting apps with native clients, by substring of the binary, name or bundle id
/// (`WhatsApp.exe`, `net.whatsapp.WhatsApp`, `ms-teams.exe`, `MSTeams_8wekyb3d8bbwe`,
/// `teams-for-linux`, `ZOOM VoiceEngine`, `us.zoom.xos`,
/// Zoom's `CptHost`, Webex's `CiscoCollabHost`).
const NATIVE_APPS: [(AppKey, &[&str]); 5] = [
    (AppKey::Teams, &["teams"]),
    (AppKey::Zoom, &["zoom", "cpthost", "aomhost"]),
    (AppKey::Webex, &["webex", "ciscocollabhost"]),
    (AppKey::Slack, &["slack"]),
    (AppKey::Whatsapp, &["whatsapp"]),
];

/// Browsers, by substring of the binary or name (`chrome`, `msedge`, the WebKit GPU process
/// Safari uses for the mic).
const BROWSERS: [&str; 11] = [
    "chrome",
    "chromium",
    "firefox",
    "msedge",
    "microsoft edge",
    "brave",
    "opera",
    "vivaldi",
    "safari",
    "com.apple.webkit",
    "librewolf",
];

/// Window titles identifying a meeting open in a browser, in priority order.
const BROWSER_TITLES: [(AppKey, &[&str]); 5] = [
    (AppKey::Meet, &["meet.google.com", "google meet", "meet - "]),
    (AppKey::Teams, &["microsoft teams"]),
    (
        AppKey::Zoom,
        &["zoom meeting", "zoom workplace", "app.zoom.us"],
    ),
    (AppKey::Webex, &["webex"]),
    // Last: only applies if no actual meeting is open in another tab.
    (AppKey::Whatsapp, &["whatsapp"]),
];

/// Processes that only exist during a meeting, for when the OS says the mic is in use
/// but does not say by whom.
const IN_MEETING_PROCESSES: [(AppKey, &[&str]); 2] = [
    (AppKey::Zoom, &["cpthost", "aomhost"]),
    (AppKey::Teams, &["teams"]),
];

/// The app's own name: eclume recordings use the mic and must not detect themselves.
const SELF_NAME: &str = "eclume";

/// eclume itself, by pid or executable — never by folder: on Windows the id is the full path,
/// and an arbitrary app in `C:\Projetos\eclume\` is not eclume.
pub fn is_self(client: &AudioClient, own_pid: u32) -> bool {
    client.pid == Some(own_pid) || names_self(client)
}

fn names_self(client: &AudioClient) -> bool {
    [&client.id, &client.name].into_iter().any(|value| {
        let file = value.rsplit(['/', '\\']).next().unwrap_or(value);
        file.to_lowercase().contains(SELF_NAME)
    })
}

fn native_app(haystack: &str) -> Option<AppKey> {
    NATIVE_APPS
        .iter()
        .find(|(_, needles)| needles.iter().any(|n| haystack.contains(n)))
        .map(|(key, _)| *key)
}

fn is_browser(haystack: &str) -> bool {
    BROWSERS.iter().any(|b| haystack.contains(b))
}

/// The meeting [`classify`] finds, if any, is in a browser: one uses the mic and no native meeting
/// app does.
pub fn in_browser(snapshot: &Snapshot) -> bool {
    let users: Vec<String> = snapshot
        .mic_users
        .iter()
        .map(AudioClient::haystack)
        .collect();
    users.iter().any(|h| is_browser(h)) && !users.iter().any(|h| native_app(h).is_some())
}

/// A browser or native Teams is using the mic: only then is reading window titles useful (the
/// browser meeting's app, the Teams meeting's subject).
pub fn wants_window_titles(users: &[AudioClient]) -> bool {
    users.iter().any(|client| {
        let haystack = client.haystack();
        is_browser(&haystack) || native_app(&haystack) == Some(AppKey::Teams)
    })
}

/// The Teams window title marker: `<subject> | Microsoft Teams`, natively and in a browser
/// (`<subject> | Microsoft Teams - Microsoft Edge`).
const TEAMS_TITLE: &str = "microsoft teams";

/// First title segments that name Teams itself or one of its sections, never a meeting
/// (lowercase, `en` and `pt-BR`).
const GENERIC_TITLES: [&str; 28] = [
    "microsoft teams",
    "teams",
    "chat",
    "calendar",
    "activity",
    "calls",
    "files",
    "apps",
    "people",
    "notifications",
    "meeting",
    "meet",
    "meet now",
    "assignments",
    "onedrive",
    "communities",
    "copilot",
    "settings",
    "calendário",
    "atividade",
    "chamadas",
    "arquivos",
    "equipes",
    "reunião",
    "notificações",
    "pessoas",
    "aplicativos",
    "reunir agora",
];

/// The meeting's identity from the window titles, when the app shows one: the subject of a Teams
/// meeting window (`Weekly sync | Microsoft Teams` → `Weekly sync`) or the Google Meet code
/// (`Meet - abc-defg-hij - Google Chrome` → `Meet abc-defg-hij`). Conservative: a generic title
/// (a Teams section, the app name) is no identity, two different candidates are ambiguous (a
/// popped-out chat beside the meeting), and every other app gives `None` — their meeting
/// windows carry no subject.
pub fn meeting_title(app: AppKey, titles: &[String]) -> Option<String> {
    let mut found: Vec<String> = Vec::new();
    for title in titles {
        let candidate = match app {
            AppKey::Teams => teams_subject(title),
            AppKey::Meet => meet_code(title).map(|code| format!("Meet {code}")),
            _ => None,
        };
        if let Some(candidate) = candidate {
            if !found.contains(&candidate) {
                found.push(candidate);
            }
        }
    }
    match found.as_slice() {
        [only] => Some(only.clone()),
        _ => None,
    }
}

/// The first ` | ` segment of a Teams title, without an unread counter (`(2) `), unless generic.
fn teams_subject(title: &str) -> Option<String> {
    if !title.to_lowercase().contains(TEAMS_TITLE) {
        return None;
    }
    let (first, _) = title.split_once(" | ")?;
    let subject = strip_counter(first.trim()).trim();
    let lower = subject.to_lowercase();
    if subject.is_empty()
        || GENERIC_TITLES.contains(&lower.as_str())
        || lower.starts_with(TEAMS_TITLE)
    {
        return None;
    }
    Some(subject.to_string())
}

/// `(3) Chat` → `Chat`: the unread counter browsers and Teams put before the title.
fn strip_counter(text: &str) -> &str {
    text.strip_prefix('(')
        .and_then(|rest| rest.split_once(") "))
        .filter(|(count, _)| !count.is_empty() && count.chars().all(|c| c.is_ascii_digit()))
        .map_or(text, |(_, rest)| rest)
}

/// The Google Meet code (`abc-defg-hij`) in a title that mentions Meet.
fn meet_code(title: &str) -> Option<String> {
    let lower = title.to_lowercase();
    if !lower.contains("meet") {
        return None;
    }
    let bytes = lower.as_bytes();
    let apart = |byte: Option<&u8>| byte.is_none_or(|b| !b.is_ascii_alphanumeric());
    (0..bytes.len()).find_map(|start| {
        let end = start + 12;
        let window = bytes.get(start..end)?;
        let shaped = window.iter().enumerate().all(|(i, b)| match i {
            3 | 8 => *b == b'-',
            _ => b.is_ascii_lowercase(),
        });
        let bounded =
            apart(start.checked_sub(1).and_then(|i| bytes.get(i))) && apart(bytes.get(end));
        // Every byte of the window is ASCII, so both ends are char boundaries.
        (shaped && bounded).then(|| lower[start..end].to_string())
    })
}

fn browser_meeting(titles: &[String]) -> Option<AppKey> {
    let titles: Vec<String> = titles.iter().map(|t| t.to_lowercase()).collect();
    BROWSER_TITLES
        .iter()
        .find(|(_, needles)| {
            titles
                .iter()
                .any(|title| needles.iter().any(|n| title.contains(n)))
        })
        .map(|(key, _)| *key)
}

/// Decides whether there is a meeting and in which app. Without mic use there is no meeting,
/// regardless of open apps.
///
/// Order: a native meeting app using the mic; a browser using the mic, refined by window
/// titles (`navegador` without a known title); mic busy without an identified owner, refined
/// by running meeting processes; any other mic user becomes `outro`.
pub fn classify(snapshot: &Snapshot) -> Option<AppKey> {
    let users: Vec<String> = snapshot
        .mic_users
        .iter()
        .filter(|client| !names_self(client))
        .map(AudioClient::haystack)
        .collect();

    if let Some(key) = users.iter().find_map(|h| native_app(h)) {
        return Some(key);
    }
    if users.iter().any(|h| is_browser(h)) {
        return Some(browser_meeting(&snapshot.window_titles).unwrap_or(AppKey::Navegador));
    }
    if !users.is_empty() {
        return Some(AppKey::Outro);
    }
    if snapshot.mic_busy {
        let processes: Vec<String> = snapshot
            .processes
            .iter()
            .map(|p| p.to_lowercase())
            .collect();
        let running = IN_MEETING_PROCESSES.iter().find(|(_, needles)| {
            processes
                .iter()
                .any(|p| needles.iter().any(|n| p.contains(n)))
        });
        return Some(running.map_or(AppKey::Outro, |(key, _)| *key));
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    fn mic(users: &[(&str, &str)]) -> Snapshot {
        Snapshot {
            mic_users: users
                .iter()
                .map(|(id, name)| AudioClient::new(*id, *name))
                .collect(),
            ..Snapshot::default()
        }
    }

    #[test]
    fn a_meeting_is_in_a_browser_only_with_no_native_app_on_the_mic() {
        assert!(in_browser(&mic(&[("msedge", "Microsoft Edge")])));
        assert!(!in_browser(&mic(&[("msedge", ""), ("zoom", "")])));
        assert!(!in_browser(&mic(&[("obs", "OBS")])));
        assert!(!in_browser(&mic(&[])));
    }

    #[test]
    fn detects_native_apps_by_binary() {
        for (id, name, expected) in [
            ("ms-teams", "ms-teams", AppKey::Teams),
            ("MSTeams_8wekyb3d8bbwe", "", AppKey::Teams),
            ("teams-for-linux", "teams-for-linux", AppKey::Teams),
            ("C:#Program Files#Zoom#bin#Zoom.exe", "Zoom", AppKey::Zoom),
            ("zoom", "ZOOM VoiceEngine", AppKey::Zoom),
            ("us.zoom.xos", "zoom.us", AppKey::Zoom),
            ("CiscoCollabHost", "", AppKey::Webex),
            ("slack", "Slack", AppKey::Slack),
            ("WhatsApp.exe", "WhatsApp", AppKey::Whatsapp),
            (
                "5319275A.WhatsAppDesktop_cv1g1gvanyjgm",
                "",
                AppKey::Whatsapp,
            ),
            ("net.whatsapp.WhatsApp", "WhatsApp", AppKey::Whatsapp),
        ] {
            assert_eq!(classify(&mic(&[(id, name)])), Some(expected), "{id}");
        }
    }

    #[test]
    fn meet_in_browser_by_window_title() {
        let mut snapshot = mic(&[("chrome", "Google Chrome")]);
        snapshot.window_titles = vec![
            "Caixa de entrada - Gmail".into(),
            "Meet - abc-defg-hij - Google Chrome".into(),
        ];
        assert_eq!(classify(&snapshot), Some(AppKey::Meet));
        assert!(wants_window_titles(&snapshot.mic_users));
        assert!(!wants_window_titles(&[AudioClient::new("zoom", "zoom")]));

        snapshot.window_titles = vec!["Chat | Microsoft Teams - Microsoft Edge".into()];
        snapshot.mic_users = vec![AudioClient::new("msedge", "Microsoft Edge")];
        assert_eq!(classify(&snapshot), Some(AppKey::Teams));
    }

    #[test]
    fn whatsapp_web_by_title_and_actual_meeting_wins() {
        let mut snapshot = mic(&[("chrome", "Google Chrome")]);
        snapshot.window_titles = vec!["(2) WhatsApp Web - Google Chrome".into()];
        assert_eq!(classify(&snapshot), Some(AppKey::Whatsapp));
        snapshot
            .window_titles
            .push("Meet - abc-defg-hij - Google Chrome".into());
        assert_eq!(classify(&snapshot), Some(AppKey::Meet));
        assert_eq!(AppKey::Whatsapp.meeting_app(), "other");
        assert_eq!(AppKey::Whatsapp.label(), "WhatsApp");
    }

    #[test]
    fn browser_without_known_title_becomes_browser() {
        let mut snapshot = mic(&[("firefox", "Firefox")]);
        assert_eq!(classify(&snapshot), Some(AppKey::Navegador));
        snapshot.window_titles = vec!["Documento sem título".into()];
        assert_eq!(classify(&snapshot), Some(AppKey::Navegador));
    }

    fn titles(list: &[&str]) -> Vec<String> {
        list.iter().map(|t| (*t).to_string()).collect()
    }

    #[test]
    fn teams_meeting_title_from_native_and_browser_windows() {
        assert_eq!(
            meeting_title(
                AppKey::Teams,
                &titles(&[
                    "Chat | Contoso | Microsoft Teams",
                    "Weekly sync | Microsoft Teams"
                ])
            ),
            Some("Weekly sync".into())
        );
        assert_eq!(
            meeting_title(
                AppKey::Teams,
                &titles(&["(2) Budget review | Microsoft Teams - Microsoft Edge"])
            ),
            Some("Budget review".into())
        );
        // The same subject in two windows is one candidate.
        assert_eq!(
            meeting_title(
                AppKey::Teams,
                &titles(&[
                    "Weekly sync | Microsoft Teams",
                    "Weekly sync | Microsoft Teams"
                ])
            ),
            Some("Weekly sync".into())
        );
        assert!(wants_window_titles(&[AudioClient::new(
            "MSTeams_8wekyb3d8bbwe",
            "MSTeams"
        )]));
    }

    #[test]
    fn generic_ambiguous_and_titleless_apps_give_no_meeting_title() {
        for generic in [
            "Chat | Microsoft Teams",
            "Calendar | Contoso | Microsoft Teams",
            "Calendário | Microsoft Teams",
            "(5) Activity | Microsoft Teams",
            "Microsoft Teams",
            "Microsoft Teams | Microsoft Teams",
            "Weekly sync - Outlook",
        ] {
            assert_eq!(
                meeting_title(AppKey::Teams, &titles(&[generic])),
                None,
                "{generic}"
            );
        }
        assert_eq!(
            meeting_title(
                AppKey::Teams,
                &titles(&[
                    "Weekly sync | Microsoft Teams",
                    "Ana Souza | Microsoft Teams"
                ])
            ),
            None
        );
        assert_eq!(
            meeting_title(
                AppKey::Zoom,
                &titles(&["Zoom Meeting", "Weekly sync | Microsoft Teams"])
            ),
            None
        );
        assert_eq!(meeting_title(AppKey::Teams, &[]), None);
    }

    #[test]
    fn meet_title_is_the_meeting_code() {
        assert_eq!(
            meeting_title(
                AppKey::Meet,
                &titles(&["Inbox - Gmail", "Meet - abc-defg-hij - Google Chrome"])
            ),
            Some("Meet abc-defg-hij".into())
        );
        assert_eq!(
            meeting_title(AppKey::Meet, &titles(&["Meet \u{2013} xyz-abcd-efg"])),
            Some("Meet xyz-abcd-efg".into())
        );
        assert_eq!(
            meeting_title(AppKey::Meet, &titles(&["Google Meet - Google Chrome"])),
            None
        );
        // Not a code: a longer word around the dashes.
        assert_eq!(
            meeting_title(AppKey::Meet, &titles(&["Meet - xabc-defg-hij - Chrome"])),
            None
        );
    }

    #[test]
    fn native_app_wins_over_browser() {
        let snapshot = mic(&[("chrome", "Google Chrome"), ("zoom", "zoom")]);
        assert_eq!(classify(&snapshot), Some(AppKey::Zoom));
    }

    #[test]
    fn eclume_itself_does_not_count() {
        assert_eq!(classify(&mic(&[("eclume-desktop", "eclume")])), None);
        assert_eq!(
            classify(&mic(&[("eclume-desktop", "eclume"), ("teams", "Teams")])),
            Some(AppKey::Teams)
        );
        let mut client = AudioClient::new("app", "app");
        client.pid = Some(42);
        assert!(is_self(&client, 42));
        assert!(!is_self(&client, 7));
        assert!(is_self(
            &AudioClient::new("/opt/eclume/eclume-desktop", ""),
            7
        ));
    }

    #[test]
    fn app_in_eclume_folder_is_not_eclume_itself() {
        let executable_path = r"C:\Projetos\eclume\x\gravador.exe";
        assert!(!is_self(&AudioClient::new(executable_path, "gravador"), 7));
        assert_eq!(
            classify(&mic(&[(executable_path, "gravador")])),
            Some(AppKey::Outro)
        );
        let installed = r"C:\Users\u\AppData\Local\eclume\eclume-desktop.exe";
        assert!(is_self(&AudioClient::new(installed, "eclume-desktop"), 7));
        assert!(is_self(&AudioClient::new("io.github.holetz.eclume", ""), 7));
    }

    #[test]
    fn idle_mic_is_not_a_meeting_even_with_teams_open() {
        let snapshot = Snapshot {
            processes: vec!["ms-teams".into(), "zoom".into()],
            window_titles: vec!["Chat | Microsoft Teams".into()],
            ..Snapshot::default()
        };
        assert_eq!(classify(&snapshot), None);
    }

    #[test]
    fn busy_mic_without_owner_uses_processes() {
        let mut snapshot = Snapshot {
            mic_busy: true,
            processes: vec!["Finder".into(), "CptHost".into()],
            ..Snapshot::default()
        };
        assert_eq!(classify(&snapshot), Some(AppKey::Zoom));
        snapshot.processes = vec!["MSTeams".into()];
        assert_eq!(classify(&snapshot), Some(AppKey::Teams));
        snapshot.processes = vec!["Finder".into()];
        assert_eq!(classify(&snapshot), Some(AppKey::Outro));
    }

    #[test]
    fn other_mic_user_becomes_other() {
        assert_eq!(
            classify(&mic(&[("obs", "OBS Studio")])),
            Some(AppKey::Outro)
        );
    }

    #[test]
    fn contract_keys_and_values() {
        for key in AppKey::ALL {
            assert_eq!(AppKey::parse(key.as_str()), Some(key));
        }
        assert_eq!(AppKey::parse("skype"), None);
        assert_eq!(AppKey::Meet.meeting_app(), "meet");
        assert_eq!(AppKey::Navegador.meeting_app(), "other");
        for key in AppKey::ALL {
            assert_eq!(
                serde_json::to_string(&key).unwrap(),
                format!("\"{}\"", key.as_str())
            );
        }
    }
}
