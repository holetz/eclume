//! The key combination the app sends to paste the text into the focused app.

use serde::{Deserialize, Serialize};

/// Which paste key is injected after the text is on the clipboard. `Shift+Insert` pastes in
/// terminals (opencode's), Chromium/Electron (Teams) and GTK; `None` only copies.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum PasteKey {
    #[default]
    ShiftInsert,
    CtrlV,
    CtrlShiftV,
    None,
}

impl PasteKey {
    pub const ALL: [Self; 4] = [Self::ShiftInsert, Self::CtrlV, Self::CtrlShiftV, Self::None];

    /// The combination as shown to the person ("Shift+Insert"); empty for `None`.
    pub fn label(self) -> &'static str {
        match self {
            Self::ShiftInsert => "Shift+Insert",
            Self::CtrlV => "Ctrl+V",
            Self::CtrlShiftV => "Ctrl+Shift+V",
            Self::None => "",
        }
    }

    /// The stable id of the config and the window (`shift-insert`).
    pub fn id(self) -> &'static str {
        match self {
            Self::ShiftInsert => "shift-insert",
            Self::CtrlV => "ctrl-v",
            Self::CtrlShiftV => "ctrl-shift-v",
            Self::None => "none",
        }
    }

    /// Whether a key is sent at all.
    pub fn injects(self) -> bool {
        self != Self::None
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ids_round_trip_through_serde_and_labels_name_the_keys() {
        for key in PasteKey::ALL {
            let json = serde_json::to_string(&key).unwrap();
            assert_eq!(json, format!("\"{}\"", key.id()));
            assert_eq!(serde_json::from_str::<PasteKey>(&json).unwrap(), key);
        }
        assert_eq!(PasteKey::default(), PasteKey::ShiftInsert);
        assert_eq!(PasteKey::CtrlShiftV.label(), "Ctrl+Shift+V");
        assert!(!PasteKey::None.injects());
        assert!(PasteKey::CtrlV.injects());
    }
}
