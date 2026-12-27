// Both locale files must carry the same keys.
export default {
  "common": {
    "close": "Close",
    "cancel": "Cancel",
    "save": "Save",
    "automatic": "Automatic"
  },
  "vocabulary": {
    "step": {
      "received": "Audio received",
      "preprocessing": "Preprocessing",
      "transcription": "Transcription",
      "speakers": "Speakers",
      "agenda_type": "Agenda type",
      "fields": "Fields",
      "summary": "Summary"
    },
    "busy": {
      "received": "Uploading",
      "preprocessing": "Preprocessing",
      "transcription": "Transcribing",
      "speakers": "Checking speakers",
      "agenda_type": "Detecting the type",
      "fields": "Filling fields",
      "summary": "Summarizing"
    },
    "stepState": {
      "pending": "waiting",
      "active": "in progress",
      "done": "done",
      "skipped": "skipped",
      "failed": "failed",
      "waiting": "waiting for you"
    },
    "reason": {
      "no_provider": "no agent configured; ask your administrator",
      "no_auto_fields": "no field is filled automatically",
      "no_types": "only the default type exists: it was kept",
      "set_by_user": "you chose the type",
      "no_agenda_type": "the recording has no agenda type",
      "before_pipeline": "recording made before automatic processing",
      "worker_without_preprocess": "the processor of this recording does not preprocess",
      "summary_deleted": "the summary was deleted",
      "cancelled": "the transcription was cancelled",
      "unnamed_speakers": "some speakers have no person; name them all to go on with the type, the fields and the summary",
      "continued_by_user": "you went on without naming every speaker",
      "naming_not_required": "the account no longer requires speaker names"
    },
    "device": {
      "recording": "Recording",
      "pending": "Waiting to upload",
      "uploading": "Uploading",
      "uploaded": "Uploaded",
      "interrupted": "Interrupted",
      "failed": "Upload failed"
    },
    "queue": {
      "offline": "The processor is down; your recording is saved and goes in when it is back.",
      "offlineSince": "The processor has been down since {time}; your recording is saved and goes in when it is back.",
      "accountNext": "Your account's turn: this is your next recording to enter the queue.",
      "quotaAt": "Your transcription minutes for the last 24 h are used up; the recording goes in at {time}.",
      "quotaLater": "Your transcription minutes for the last 24 h are used up; the recording goes in when the window frees up.",
      "position": "#{position} in the queue",
      "starts": "starts in {eta} (estimate)",
      "waiting": "Waiting for its turn in the transcription queue.",
      "dayTime": "{date} at {time}",
      "lessThanMinute": "less than 1 min",
      "minutes": "about {minutes} min",
      "hours": "about {hours} h",
      "hoursMinutes": "about {hours} h {minutes} min",
      "accountAhead": {
        "one": "Behind 1 recording of yours that arrived earlier.",
        "other": "Behind {count} recordings of yours that arrived earlier."
      }
    },
    "server": {
      "na_fila": "Queued",
      "em_andamento": "In progress",
      "aguardando_locutores": "Awaiting speakers",
      "pronta": "Ready",
      "falhou": "Failed",
      "cancelada": "Cancelled"
    }
  },
  "help": {
    "integrations": "Integrations",
    "title": "Help",
    "firstSteps": "First steps",
    "permissions": "Microphone permissions",
    "folder": "Synced folder",
    "shortcuts": "Keyboard shortcuts",
    "center": "Open the help center",
    "problem": "Report a problem…",
    "attachLog": "Attach eclume.log",
    "close": "Close",
    "global": "Anywhere on this computer",
    "window": "In this window",
    "change": "Change shortcuts in settings",
    "import": "Import file",
    "settings": "Settings",
    "version": "eclume {version}",
    "shortcut": {
      "record": "Start / stop recording",
      "note": "New voice note",
      "marker": "Add marker",
      "split": "Split recording"
    }
  },
  "updates": {
    "heading": "Updates",
    "check": "Check for updates",
    "install": "Install",
    "checking": {
      "title": "Checking for updates…",
      "text": "Asking your eclume server."
    },
    "current": {
      "title": "eclume is up to date",
      "text": "Version {version} is the latest your server offers."
    },
    "available": {
      "title": "Version {version} is available",
      "text": "Install it now or leave it to the automatic update."
    },
    "downloading": {
      "title": "Downloading version {version}…",
      "text": "You can keep using eclume."
    },
    "waiting": {
      "title": "Version {version} is waiting"
    },
    "busy": {
      "recording": "A recording is in progress. It installs after the recording ends.",
      "syncing": "An upload is in progress. It installs after the upload ends.",
      "dictating": "A dictation is in progress. It installs after the dictation ends."
    },
    "installing": {
      "title": "Installing version {version}…",
      "text": "Your computer may ask for the administrator password."
    },
    "installed": {
      "title": "Version {version} is installed",
      "text": "Restarting eclume…",
      "later": "eclume restarts when the recording, dictation or upload ends."
    },
    "refused": {
      "title": "Version {version} was not installed",
      "text": "The administrator password was refused or the prompt was closed. You can install it whenever you want."
    },
    "failed": {
      "title": "The update did not finish",
      "development": "A development build does not update itself.",
      "noServer": "No server is configured. Set its address in the Server tab.",
      "ca": "The server's certificate authority cannot be read. Check it in the Server tab.",
      "unreachable": "The server is out of reach. Check the connection and try again.",
      "manifest": "The server has no update information it can read. Tell whoever runs it.",
      "download": "The download failed. Try again.",
      "install": "The installation failed. Try again, or install the package from your server's downloads.",
      "app": "eclume could not run the check."
    }
  },
  "home": {
    "settings": "Settings",
    "loading": "Loading…",
    "startRecording": "Start recording",
    "automatic": "Started automatically. Stops when the meeting ends.",
    "import": "Import file…",
    "policySettings": "Change in settings",
    "policy": {
      "record": "Record",
      "ask": "Ask",
      "ignore": "Ignore"
    },
    "meetingDetected": "Meeting detected",
    "notNow": "Not now",
    "guardTitle": "Still recording?",
    "guardText": "{reason} · stops in {minutes} min",
    "guardKeep": "Keep recording",
    "guardStop": "Stop now",
    "split": "Split recording",
    "splitTitle": "Looks like a different meeting",
    "splitText": "Split the recording?",
    "splitTextTitled": "{title} · Split the recording?",
    "splitDo": "Split",
    "splitKeep": "Keep",
    "uploadQueue": "Upload queue",
    "today": "Today, {time}",
    "yesterday": "Yesterday, {time}",
    "recording": "Recording{origin}{elapsed}",
    "meeting": "Meeting in {app}",
    "updated": "Updated to {version}",
    "policyTitle": "Meetings in {app}",
    "prompt": "{app} is using the microphone. Record?",
    "detecting": "Idle, watching for meetings",
    "allUploaded": "Everything uploaded",
    "interrupted": "interrupted",
    "gotIt": "Got it",
    "error": "Something went wrong",
    "notice": "Notice",
    "upload": "Upload",
    "stopRecording": "Stop recording",
    "tokenAccount": "Connected with a personal token",
    "signOut": "Sign out",
    "server": "Server",
    "uploading": {
      "one": "Uploading 1 recording",
      "other": "Uploading {count} recordings"
    },
    "idleQueue": {
      "one": "Idle · 1 recording queued",
      "other": "Idle · {count} recordings queued"
    },
    "queueSummary": {
      "one": "{uploaded} of {count} uploaded",
      "other": "{uploaded} of {count} uploaded"
    },
    "leftOut": "Left out, the server refused it: {fields}",
    "leftOutFields": {
      "title": "title",
      "agenda_type_id": "agenda type",
      "markers": "markers",
      "language": "language",
      "recorded_at": "date",
      "filename": "file name",
      "capture": "recording context"
    }
  },
  "recent": {
    "label": "Recent recordings",
    "title": "Recent",
    "empty": "No recordings yet.",
    "summaryReady": "Summary ready",
    "noSummary": "Ready without a summary",
    "summaryFailed": "Summary failed",
    "transcriptionFailed": "Transcription failed",
    "needsYou": "Needs you",
    "uploadFailed": "Upload failed; the app will retry automatically.",
    "retrySummary": "Open on the web to generate the summary again.",
    "seeReason": "Open on the web to see why.",
    "transientFailure": "Temporary failure; the server will retry.",
    "recording": "Recording",
    "summaryCopied": "Summary copied as Markdown.",
    "copied": "Copied",
    "copySummary": "Copy summary",
    "uploading": "Uploading…",
    "tryNow": "Try now",
    "openWeb": "Open on the web",
    "noResponse": "No response from the server; retrying.",
    "alertCount": {
      "one": "1 needs you",
      "other": "{count} need you"
    },
    "resolveWeb": "{stage}{state}{reason} · resolve on the web.",
    "progress": "Transcription {percent}%"
  },
  "note": {
    "marker": "Marker",
    "placeholder": "Short note (optional)",
    "new": "New note",
    "stopAfter": " · stops after {seconds} s of silence",
    "recording": "Recording a note{stop}",
    "silence": "Silence · stops in {seconds} s",
    "stop": "Stop note · {time}",
    "markerLabel": "Marker note at {time}",
    "label": "Note",
    "markerCount": {
      "one": "1 marker",
      "other": "{count} markers"
    }
  },
  "firstRun": {
    "title": "Welcome",
    "back": "Back",
    "searching": "Looking for the server on the network…",
    "server": "Server",
    "trustTitle": "Check with your server administrator",
    "fingerprintPrefix": "The certificate fingerprint for ",
    "fingerprintSuffix": " is:",
    "trustContinue": "Trust and continue",
    "email": "Email",
    "password": "Password",
    "signIn": "Sign in",
    "noAccount": "No account?",
    "signUp": "Create one on the web",
    "advanced": "Advanced",
    "advancedHint": "Sign in with a code or enter the address",
    "pairingCode": "Pairing code",
    "pairingPlaceholder": "K7Q-4MX",
    "pair": "Sign in with the code",
    "pairingHint": "Generate the code on the web, under My settings › Desktop app. Valid for 10 minutes.",
    "address": "Server address",
    "addressPlaceholder": "server.local:8443",
    "useAddress": "Use this address",
    "searchAgain": "Search the network again",
    "serverLabel": "{name} on {host}",
    "origins": {
      "installer": "Came with this installer",
      "network": "Found on the network",
      "typed": "Entered address"
    },
    "useAnother": "Use another",
    "noServers": "No server on the network. Enter the address under Advanced.",
    "missingCode": "Enter the 6-character code shown on the web.",
    "invalidAddress": "Invalid address: enter the server host, with or without https.",
    "chooseServer": "Choose the server before creating an account."
  },
  "import": {
    "title": "Import a file",
    "close": "Close",
    "drop": "Drop audio or video here",
    "or": "or",
    "choose": "choose a file",
    "converting": "Converting to Opus…",
    "confirm": "Add to upload queue",
    "cancel": "Cancel",
    "errorTitle": "Could not import",
    "dateOrigin": {
      "fileMtime": "Recorded on · file modification date; please check.",
      "metadata": "Recorded on · read from the file. Change it if incorrect."
    },
    "noAudio": "{name} has no audio."
  },
  "dictation": {
    "settings": {
      "title": "Dictation",
      "enabled": "Dictate with shortcuts",
      "hint": "Hold a shortcut, speak, let go: the text is pasted into the app you are using. Slot 1 pastes the raw text; slots 2 to 9 apply the template with that number.",
      "pasteKey": "Paste key",
      "pasteKeyHint": "What eclume presses to paste. Shift+Insert works in terminals too.",
      "pasteNone": "Only copy",
      "history": "History",
      "historyHint": "How many dictations stay on this computer",
      "restore": "Restore the clipboard",
      "restoreHint": "After pasting, the clipboard goes back to what it held before. The dictation stays in the history.",
      "notify": "Notify when the dictation is ready",
      "notifyHint": "When the text could only be copied, the notice always shows.",
      "indicator": "Show the indicator while dictating",
      "indicatorHint": "A small window near the clock shows the level, the time and the result. It never takes the focus.",
      "sounds": "Play sounds while dictating",
      "soundsHint": "A short sound when the microphone starts listening, when it stops and when something fails. Never while a meeting or note is being recorded.",
      "soundVolume": "Sound volume",
      "volumeLow": "Low",
      "volumeMedium": "Medium",
      "volumeHigh": "High",
      "shortcuts": "Dictation shortcuts",
      "raw": "Dictate (raw text)",
      "slot": "Dictate with template {n}",
      "window": "Open the dictation window"
    },
    "window": {
      "title": "Dictation",
      "idle": "Press a dictation shortcut to start.",
      "recording": "Listening…",
      "working": "Writing…",
      "opening": "Opening the microphone…",
      "transcribing": "Transcribing…",
      "loadingModel": "Loading the model…",
      "rewriting": "Applying “{name}”…",
      "pasting": "Pasting…",
      "hold": "Release the shortcut to paste.",
      "toggle": "Press the shortcut again to paste.",
      "cancel": "Cancel",
      "close": "Close",
      "history": "History",
      "empty": "Nothing dictated yet.",
      "copy": "Copy",
      "paste": "Paste again",
      "clear": "Clear history",
      "raw": "Raw text",
      "template": "Apply template",
      "templates": "Templates",
      "noTemplates": "No templates yet.",
      "slotNone": "No slot",
      "slotN": "Slot {n}",
      "name": "Name",
      "instruction": "Instruction",
      "save": "Save",
      "new": "New template",
      "delete": "Delete",
      "failed": "Could not complete the action."
    },
    "indicator": {
      "pasted": "Pasted",
      "copied": "Copied: paste it yourself",
      "copiedKey": "Copied: press {key} to paste",
      "noSpeech": "No speech heard",
      "rewriteFailed": "The template failed: the raw text went instead",
      "failed": "Dictation failed",
      "maxDuration": "Stopped at the time limit",
      "silent": "Nothing heard: check the microphone",
      "retry": "Try again",
      "undo": "Undo",
      "cancelled": "Cancelled"
    }
  },
  "integrations": {
    "connect": "Connect to the server",
    "folder": "Show folder",
    "version": "version {version}",
    "working": "Working…",
    "keep": "Keep it on",
    "turnOffConfirm": "Turn off and delete",
    "action": {
      "turn_on": "Turn on",
      "turn_off": "Turn off",
      "install": "Install"
    },
    "state": {
      "not_found": "Not found on this computer",
      "installed": "Installed",
      "not_installed": "Not installed",
      "restart": "Waiting for a restart",
      "approval": "Waiting for you",
      "off": "Turned off here",
      "failed": "Failed",
      "unavailable": "Not available",
      "manual": "Install by hand",
      "by_hand": "Loaded by hand",
      "duplicated": "Installed twice",
      "removed": "Removed in the browser",
      "disabled_in_browser": "Turned off in the browser",
      "disabled_in_gnome": "Turned off in GNOME"
    },
    "note": {
      "browser_pending": "The browser installs it the next time it starts.",
      "browser_older": "The browser has an earlier version. Restart it to update.",
      "browser_leaving": "The browser removes it the next time it starts.",
      "browser_removed": "The browser does not take it again. Load it by hand: open {page}, turn on Developer mode, choose Load unpacked and pick the folder.",
      "browser_by_hand": "You loaded it from a folder, so eclume installs nothing here.",
      "browser_duplicated": "There are two copies, the one from eclume and one loaded by hand. Remove one in the browser.",
      "browser_store": "eclume does not look for browsers on this system. If you use this one, it installs only from its store: open {page}, turn on Developer mode, choose Load unpacked and pick the folder.",
      "browser_administrator": "This browser takes extensions only from the administrator's folders. Open {page}, turn on Developer mode, choose Load unpacked and pick the folder.",
      "firefox_not_built": "The Firefox extension is not available yet.",
      "no_browser": "No Chrome, Edge, Chromium or Firefox was found.",
      "opencode_not_found": "eclume found no OpenCode settings folder.",
      "opencode_approval": "OpenCode picks it up the next time it starts, and asks you to approve it after every change. eclume cannot see your answer.",
      "gnome_not_found": "The extension comes with the .deb package.",
      "gnome_log_out": "Log out of your session and back in.",
      "gnome_older": "This session still runs the earlier version. Log out and back in.",
      "gnome_version": "This GNOME version is not supported by the extension. Press the dictation shortcut to start and again to stop: holding it may not work. The text goes to the clipboard, the indicator does not appear and GNOME places the dictation window. A newer eclume may support it.",
      "gnome_enabled_outside": "Turned on in GNOME itself.",
      "browser_by_hand_off": "The copy you loaded by hand is still there. To stop it, remove it in the browser.",
      "browser_by_hand_leaving": "The copy you loaded by hand is still there. The browser removes the one from eclume the next time it starts.",
      "browser_disabled": "Turn it on in {page}.",
      "browser_failed": "eclume could not change the extension here. Quit eclume from the tray and open it again.",
      "browser_key_damaged": "eclume cannot read the key that signs the extension and does not replace it. Restore the file below, or its permission, then quit eclume from the tray and open it again. If you cannot restore it: click the extension's icon, where the calls not sent yet are listed, wait for them to be sent, delete the file, then turn the extension off and on here.",
      "browser_key_missing": "The key that signs the extension is gone, and a browser on this computer has, or may have, the installed copy. eclume makes no other key, so that what was not sent is not deleted. Restore the file below, then quit eclume from the tray and open it again. If you cannot restore it: click the extension's icon, where the calls not sent yet are listed, wait for them to be sent, then turn the extension off and on here.",
      "report_failed": "eclume could not read this. Leave this tab and open it again.",
      "opencode_left": "The plugin files are still there. Turn off again to remove them.",
      "opencode_link": "The plugin folder is a link eclume did not make, so it stays. Remove it yourself to turn the plugin off.",
      "opencode_off_failed": "eclume could not turn the plugin off. Turn it on and off again.",
      "opencode_install_failed": "eclume could not write the plugin. Press Install to try again.",
      "gnome_turn_on": "Turn it on here. If it stays off, allow extensions in the GNOME Extensions app.",
      "gnome_silent": "GNOME Shell did not answer. Log out and back in.",
      "gnome_error": "GNOME could not run the extension. Log out and back in; if it repeats, turn it off.",
      "gnome_still_on": "GNOME still runs the extension. Turn it off again, or in the GNOME Extensions app.",
      "gnome_enable_failed": "GNOME did not turn the extension on. Try again, or log out and back in."
    },
    "browser_extension": {
      "title": "Browser extension",
      "description": "Records a call that runs in the browser.",
      "confirmTitle": "Turn off the browser extension?",
      "confirmText": "The browser removes the copy eclume installed at its next start, with its connection and the calls it has not sent. They cannot be recovered."
    },
    "opencode": {
      "title": "OpenCode dictation",
      "description": "Dictate into OpenCode Desktop."
    },
    "gnome": {
      "title": "GNOME Shell extension",
      "description": "Holds the dictation keys, pastes the text and places the indicator."
    },
    "loading": "Reading the integrations…"
  },
  "settings": {
    "title": "Settings",
    "back": "Back",
    "tabs": {
      "general": "General",
      "meetings": "Meetings",
      "audio": "Audio",
      "dictation": "Dictation",
      "storage": "Storage",
      "folder": "Folder",
      "server": "Server",
      "integrations": "Integrations"
    },
    "appearance": "Appearance",
    "theme": "Theme",
    "themeHint": "Light, dark or follow the system",
    "themeSystem": "System",
    "themeLight": "Light",
    "themeDark": "Dark",
    "recentWindow": "Recent recordings in the window",
    "recentWindowHint": "Status, alerts and Copy summary at the top of the main window",
    "hide": "Hide",
    "recentTray": "Recent recordings in the tray menu",
    "recentTrayHint": "Title, status and actions in the icon menu next to the clock",
    "startup": "Startup",
    "startWithSystem": "Start with the computer",
    "startupHint": "eclume opens automatically in the tray when you sign in to your computer, so you never miss a meeting.",
    "notifications": "Notifications",
    "notifySummary": "Notify when a recording finishes processing",
    "notificationsHint": "For all recordings in the account: summary ready (with \"Copy\"), ready without a summary or failed.",
    "detect": "Detect meetings",
    "detectHint": "eclume watches which app uses the microphone. Recording always appears in the tray.",
    "meetingStarts": "When a meeting starts in",
    "restoreDefaults": "Restore defaults",
    "meetingStopHint": "Automatic recording stops when the meeting ends. A recording you start continues until you stop it.",
    "guard": "Stop forgotten recordings",
    "guardHint": "Asks first; with no answer in 2 min, the recording stops and the silent end is dropped.",
    "guardMeetingOver": "After the meeting ends",
    "guardSilence": "Without voice",
    "guardMaxHours": "Longer than",
    "onChange": "When the meeting changes",
    "onChangeOption": {
      "by_origin": "By origin",
      "split": "Split",
      "ask": "Ask",
      "ignore": "Ignore"
    },
    "onChangeHint": {
      "by_origin": "Automatic recordings split into one per meeting; a recording you started asks first. A marker always goes where the meeting changed.",
      "split": "Always split into one recording per meeting. A marker always goes where the meeting changed.",
      "ask": "Always ask before splitting. A marker always goes where the meeting changed.",
      "ignore": "Keep one recording; only a marker goes where the meeting changed."
    },
    "sources": "Sources",
    "microphone": "Microphone",
    "systemAudio": "System audio",
    "sourcesHint": "Captures the other people on the call through the speakers or headphones. Both sources become one file; \"None\" leaves one out.",
    "test": {
      "mic": "Speak to test",
      "system": "Play something to test"
    },
    "transcription": "Transcription",
    "transcriptionLanguage": "Transcription language",
    "accountDefault": "Account default",
    "languages": {
      "auto": "Detect automatically",
      "pt": "Portuguese",
      "es": "Spanish",
      "en": "English"
    },
    "transcriptionHint": "Applies to future meetings and notes you upload. Choose the account default on the web, under Account.",
    "shortcutsTitle": "Shortcuts anywhere on the computer",
    "voiceNotes": "Voice notes",
    "silence": "Stop after silence",
    "silenceHint": "Ends the note when you stop speaking",
    "never": "Never",
    "retentionTitle": "After the server confirms a recording",
    "deleteLocal": "Delete the local copy",
    "deleteLocalHint": "Frees up space immediately",
    "keepDays": "Keep for a few days",
    "keepDaysHint": "Default · up to 3650 days",
    "daysLabel": "Days",
    "days": "days",
    "keepForever": "Keep forever",
    "keepForeverHint": "Nothing is deleted from this computer",
    "retentionHint": "Recordings that have not been uploaded are never deleted.",
    "localFolder": "Local folder",
    "showFolder": "Show",
    "retry": "Retry failed uploads",
    "folderEnable": "Sync summaries to a folder",
    "folderHint": "Each recording’s summary becomes a Markdown file and its transcript a JSONL file in a folder on this computer. Applies to your entire library, including recordings made elsewhere.",
    "folderDestination": "Destination folder",
    "noneFemale": "None",
    "folderChoose": "Choose folder…",
    "folderTranscripts": "Include transcripts (.jsonl)",
    "folder": {
      "off": "Off",
      "choose": "Choose a folder to start",
      "syncing": "Syncing…",
      "waiting": "Waiting for the first cycle",
      "synced": "Synced at {time} · {loaded} in the last cycle",
      "recordings": {
        "zero": "0 recordings read",
        "one": "1 recording read",
        "other": "{count} recordings read"
      }
    },
    "folderNow": "Sync now",
    "folderLayout": "How the folder is organized",
    "folderRules": {
      "collectionsTitle": "Collections become subfolders, each divided by month.",
      "example": "Example:",
      "examplePath": "Clients/2026-09/",
      "collectionsBody": ". A recording in several collections appears in each; those without a collection go in",
      "uncollected": "sem-colecao",
      "collectionsEnd": ". Organize collections in eclume on the web.",
      "nameTitle": "Names that sort by date.",
      "nameBody": ": date, time and recording reference (the same \"ref.\" as eclume on the web). The title goes inside the file, rather than in its name.",
      "filesTitle": "Summary and transcript side by side.",
      "summaryPrefix": "The summary is a",
      "transcriptPrefix": "with properties at the top; the transcript is a",
      "filesEnd": "with the same name.",
      "obsidianTitle": "Obsidian vault.",
      "obsidianPrefix": "Open the folder as a vault: Obsidian reads",
      "obsidianMiddle": "and ignores",
      "obsidianEnd": ", so transcripts do not clutter search or the graph.",
      "agentTitle": "Agent workspace folder.",
      "agentPrefix": "The app maintains an",
      "agentEnd": "at the root explaining to an agent (such as Claude Code) how to read and search the files.",
      "mirrorTitle": "It is a mirror.",
      "mirrorBody": "eclume overwrites the files it generated; edit a copy. Your own files in the folder are never touched."
    },
    "folderHelp": "Learn more in help",
    "signIn": "Sign in with email and password",
    "signOut": "Sign out",
    "serverAddress": "Server address",
    "advanced": "Advanced",
    "advancedHint": "For servers with a separate API or their own certificate",
    "apiAddress": "API address",
    "apiPlaceholder": "Same as the server",
    "extraCa": "Extra certificate authority",
    "remove": "Remove",
    "choose": "Choose…",
    "caHint": "PEM file. Only needed when the server uses its own certificate.",
    "save": "Save",
    "testConnection": "Test connection",
    "locale": {
      "title": "Language",
      "automatic": "Automatic (account, then system)",
      "en": "English",
      "ptBR": "Portugu\u00eas (Brasil)"
    },
    "mode": {
      "portal": "Through the system shortcut portal. Confirm the combinations if asked.",
      "system": "In this session (Wayland), create a system shortcut for each command below.",
      "created": "In this session (Wayland), GNOME shortcuts call eclume.",
      "create": "In this session (Wayland), create GNOME shortcuts so eclume can receive keyboard commands."
    },
    "connection": {
      "empty": "Connected · no uploads yet",
      "upload": "Connected · last upload {time}"
    },
    "shortcutBackground": "Works with eclume in the background",
    "capture": "Press the combination…",
    "cancel": "Cancel",
    "change": "Change",
    "gnome": {
      "remove": "Remove GNOME shortcuts",
      "create": "Create GNOME shortcuts",
      "creating": "Creating shortcuts…",
      "removing": "Removing shortcuts…",
      "created": "Shortcuts created in GNOME.",
      "removed": "Shortcuts removed from GNOME."
    },
    "modifierRequired": "Use Ctrl, Alt, Shift or ⌘ with the key.",
    "systemDefault": "System default",
    "none": "None",
    "followOutput": "Follow the current output",
    "stop": "Stop",
    "account": {
      "personal": "Connected with a personal token",
      "empty": "No account on this computer",
      "replaceToken": "Sign in with email and password to replace the token with your account",
      "signInHint": "Sign in to upload recordings",
      "keyring": "System keyring unavailable",
      "keyringHint": "eclume cannot read your credential from the system keyring now. Test connection tries again.",
      "connected": "Connected to {server}"
    },
    "invalidDays": "Use 1 to 3650 days.",
    "retrySuccess": "Failed uploads will be retried.",
    "serverSaved": "Server settings saved.",
    "testing": "Testing…",
    "apps": {
      "teams": {
        "title": "Microsoft Teams",
        "subtitle": "App or browser tab"
      },
      "zoom": {
        "title": "Zoom",
        "subtitle": "App or browser tab"
      },
      "meet": {
        "title": "Google Meet",
        "subtitle": "Browser tab"
      },
      "webex": {
        "title": "Webex",
        "subtitle": "App or browser tab"
      },
      "slack": {
        "title": "Slack",
        "subtitle": "Calls"
      },
      "whatsapp": {
        "title": "WhatsApp",
        "subtitle": "App or WhatsApp Web tab"
      },
      "navegador": {
        "title": "Browser",
        "subtitle": "Microphone in use, meeting not recognized"
      },
      "outro": {
        "title": "Other app",
        "subtitle": "Dictation, voice recorders, games"
      }
    },
    "policy": {
      "auto": "Record",
      "ask": "Confirm",
      "ignore": "Ignore"
    },
    "accountDefaultNamed": "Account default: {name}",
    "systemDefaultNamed": "System default · {name}",
    "disconnectedMic": "{name} (disconnected)",
    "disconnectedOutput": "{name} (disconnected)",
    "shortcut": {
      "record": "Start or stop recording",
      "note": "New note",
      "marker": "Add marker",
      "split": "Split recording"
    },
    "registration": {
      "in_use": "In use by another app",
      "unavailable": "Unavailable in this session",
      "system": "Create the shortcut in the system"
    },
    "storageUsed": {
      "zero": "0 recordings · {size} on this computer",
      "one": "1 recording · {size} on this computer",
      "other": "{count} recordings · {size} on this computer"
    }
  }
};
