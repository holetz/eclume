//! The programs the app connects to, as the Integrations tab shows them: one entry per integration
//! in [`INTEGRATIONS`], each with its lines (a state, a note and the actions of the line) and the one
//! action that turns it on or off. Each module reports and changes its own. Contract:
//! `docs/standards/code/desktop-interface.md` §The Integrations tab.

use anyhow::{Context, Result};
use serde::Serialize;
use tauri::{AppHandle, Manager};

use crate::state::AppState;

/// What the app knows of a line. Nothing here is a guess about what another program did.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum LineState {
    /// The program is not on this computer.
    NotFound,
    Installed,
    /// The program is here and what the app gives it is not.
    NotInstalled,
    /// Takes effect when the program restarts.
    Restart,
    /// Waits for something only the person does.
    Approval,
    /// Installed, and the person turned it off in the browser's own settings.
    DisabledInBrowser,
    /// Installed, and the person turned it off in GNOME.
    DisabledInGnome,
    Off,
    Failed,
    /// Not possible on this system, or not built yet.
    Unavailable,
    /// The person installs it by hand.
    Manual,
    ByHand,
    Duplicated,
    Removed,
}

/// The one action an integration offers in its state.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Action {
    TurnOn,
    TurnOff,
    Install,
}

#[derive(Debug, Serialize)]
pub struct Line {
    pub id: &'static str,
    /// A program's own name; `null` when the integration has a single line.
    pub name: Option<&'static str>,
    pub state: LineState,
    /// Suffix of the catalog key `integrations.note.<note>`.
    pub note: Option<&'static str>,
    /// Why it failed, in the words of the system.
    pub reason: Option<String>,
    pub version: Option<String>,
    /// The address the person types in that program.
    pub page: Option<&'static str>,
    /// Offers to open the server's page that connects the browser extension.
    pub connect: bool,
    /// Offers to show the folder to load by hand.
    pub folder: bool,
}

impl Line {
    pub fn new(id: &'static str, state: LineState) -> Self {
        Self {
            id,
            name: None,
            state,
            note: None,
            reason: None,
            version: None,
            page: None,
            connect: false,
            folder: false,
        }
    }

    pub fn note(mut self, note: &'static str) -> Self {
        self.note = Some(note);
        self
    }
}

#[derive(Debug, Serialize)]
pub struct Report {
    pub action: Option<Action>,
    /// The action deletes something of the person's: the window asks first.
    pub confirm: bool,
    pub lines: Vec<Line>,
}

impl Report {
    pub fn single(line: Line, action: Option<Action>) -> Self {
        Self {
            action,
            confirm: false,
            lines: vec![line],
        }
    }
}

struct Entry {
    id: &'static str,
    /// `None` where the integration does not apply: the window shows no row.
    report: fn(&AppHandle) -> Result<Option<Report>>,
    /// Saves the choice and applies it at once.
    set: fn(&AppHandle, bool) -> Result<()>,
}

/// Every integration. A new one is an entry here and its strings in the window's catalogs.
const INTEGRATIONS: &[Entry] = &[
    Entry {
        id: "browser_extension",
        report: crate::browser_extension::report,
        set: crate::browser_extension::set_enabled,
    },
    Entry {
        id: "opencode",
        report: crate::opencode_plugin::report,
        set: crate::opencode_plugin::set_enabled,
    },
    Entry {
        id: "gnome",
        report: crate::gnome_extension::report,
        set: crate::gnome_extension::set_enabled,
    },
];

#[derive(Debug, Serialize)]
pub struct Integration {
    id: &'static str,
    #[serde(flatten)]
    report: Report,
}

/// One that cannot be read shows its failure and does not hide the others.
fn list(app: &AppHandle) -> Vec<Integration> {
    INTEGRATIONS
        .iter()
        .filter_map(|entry| {
            let report = match (entry.report)(app) {
                Ok(report) => report?,
                Err(err) => {
                    let mut line = Line::new(entry.id, LineState::Failed);
                    line.note = Some("report_failed");
                    line.reason = Some(format!("{err:#}"));
                    Report::single(line, None)
                }
            };
            Some(Integration {
                id: entry.id,
                report,
            })
        })
        .collect()
}

#[tauri::command(async)]
pub fn integrations(app: AppHandle) -> Vec<Integration> {
    list(&app)
}

#[tauri::command(async)]
pub fn set_integration(
    app: AppHandle,
    id: String,
    enabled: bool,
) -> Result<Vec<Integration>, String> {
    INTEGRATIONS
        .iter()
        .find(|entry| entry.id == id)
        .with_context(|| format!("unknown integration: {id}"))
        .and_then(|entry| (entry.set)(&app, enabled))
        .map_err(|err| format!("{err:#}"))?;
    Ok(list(&app))
}

/// The server's page that connects the browser extension. `origem=app` makes it start at connecting
/// instead of at downloading the extension this app may have installed.
fn extension_page(web_url: &str) -> String {
    format!("{}/extensao?origem=app", web_url.trim_end_matches('/'))
}

#[tauri::command]
pub fn open_extension_page(app: AppHandle) -> Result<(), String> {
    use tauri_plugin_opener::OpenerExt;
    app.state::<AppState>()
        .web_url()
        .and_then(|web| {
            app.opener()
                .open_url(extension_page(&web), None::<&str>)
                .map_err(anyhow::Error::from)
        })
        .map_err(|err| format!("{err:#}"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_ids_are_the_ones_the_window_has_strings_for() {
        let ids: Vec<_> = INTEGRATIONS.iter().map(|entry| entry.id).collect();
        assert_eq!(ids, ["browser_extension", "opencode", "gnome"]);
        for catalog in [
            include_str!("../../ui/js/locales/en.js"),
            include_str!("../../ui/js/locales/pt-BR.js"),
        ] {
            for id in ids.iter() {
                assert!(catalog.contains(&format!("\"{id}\": {{")), "{id}");
            }
        }
    }

    #[test]
    fn the_extension_page_is_on_the_server() {
        assert_eq!(
            extension_page("https://eclume.local/"),
            "https://eclume.local/extensao?origem=app"
        );
    }
}
