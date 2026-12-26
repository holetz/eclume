---
type: standard
title: Desktop app interface in the Design System
description: The desktop app's window and tray follow the eclume Design System — HTML and ES modules with no framework or bundler, a faithful eclume.css (the same copy as the web), fonts.css and app.css, tauri.js as the only contact with Tauri, one section per view, a selectable theme (Sistema, Claro or Escuro), a CSP with no inline style, embedded Lucide icons, the global shortcuts by mode (global, Wayland portal or system shortcut) and the window ones, the OpenCode Desktop dictation plugin the app installs and its `--dictate-stdin` mode, the state and commands of the browser extension it installs, the window on Linux, the help menu, the "Atualizado para X" notice, the Recentes panel at the top of the main view and the Playwright tests with a simulated Tauri.
resource: desktop/ui/**, desktop/ui-tests/**, desktop/gnome-extension/**, desktop/src-tauri/src/gnome_extension.rs, desktop/opencode-plugin/**, desktop/src-tauri/src/opencode_plugin.rs, desktop/src-tauri/src/browser_extension.rs, desktop/src-tauri/src/dictate_cli.rs, desktop/scripts/sync_ds.sh, desktop/scripts/cdp.mjs, desktop/scripts/gnome-shell/**, desktop/src-tauri/tests/ui_assets.rs, desktop/src-tauri/src/shortcuts.rs, desktop/src-tauri/tauri.conf.json
tags: [code, desktop, design-system, ui, css, tauri, playwright, atalhos, opencode]
timestamp: 2026-12-25
audience: both
authority: current
source: holetz/eclume#40, holetz/eclume#57, holetz/eclume#88, holetz/eclume#125, holetz/eclume#130, holetz/eclume#114, holetz/eclume#120, holetz/eclume#141, holetz/eclume#147, holetz/eclume#400, holetz/eclume#401, holetz/eclume#435, holetz/eclume#628, holetz/eclume#637, holetz/eclume#760, holetz/eclume#817, quenching:specs/818.md
maintainer: holetz
---

# Desktop app interface in the Design System

The window (520 × 600) and the tray menu of the desktop app follow the frames of
`design-system/examples/desktop.html`, from the eclume Design System, in variant A where the frame
marks "Pending stage 2". The texts stay in pt-BR. The same DS applies to the web
([web-design-system.md](web-design-system.md)), and the two copies of the CSS are one and the same.

## No framework

- The UI is HTML and JS in **native ES modules** (`<script type="module">`), served by the Tauri
  protocol as static `frontendDist`. There is no bundler, lockfile or build step: the host's
  `cargo tauri build` and `cargo xwin` run without Node.
- There are five views, with all state coming from Rust. A framework would bring a bundler and a
  build into the release just to draw lists.

## Style layers

In the order of `index.html`:

| File | What it holds |
|---|---|
| `fonts.css` | `@font-face` for Archivo 400–800 and IBM Plex Mono 400/500, latin subset, pointing to `fonts/*.woff2` (with the `OFL.txt`) |
| `eclume.css` | a faithful copy of the DS `styles.css` without the Google Fonts `@import`; **byte for byte equal** to `web/src/styles/eclume.css` |
| `app.css` | product only: `.tray.tray-window` filling the whole window, the utilities the examples do through `style=""` (`.row`, `.stack`, `.grid-2`...), the 16-bar meter, the first-run fields |

- **Syncing.** `desktop/ui/eclume.css` is generated from `design-system/styles.css` by
  `uv run python design-system/sync.py`, together with the web and phone copies
  ([web-design-system.md](web-design-system.md)); `bash desktop/scripts/sync_ds.sh` only
  downloads the `@fontsource` fonts through `npm pack` into a temporary directory, at the same
  version as the web, without depending on `web/node_modules`. A product adjustment goes in
  `app.css`, never in `eclume.css`.
- **CSS with LF.** `.gitattributes` pins `*.css text eol=lf`: the equality test compares bytes,
  and a Windows checkout with `core.autocrlf=true` would bring the web one with CRLF.
- **Tokens.** The DS classes already use `--color-rec` (terracotta, reserved for recording),
  `--speaker-2` and `--color-success`. The `--rec → --color-accent` map in the DS readme
  contradicts the Color section, and the Color section prevails. The `--radius-*` are 0: every
  corner is square.

## CSP and DOM

- The window's CSP is `default-src 'self' ipc: http://ipc.localhost`. It blocks `style=""`, and
  no style attribute goes into the HTML. Dynamic values (the `--h` of each meter bar) go through
  `el.style.setProperty`, which the CSP allows.
- The window loads nothing from outside: no font, no script, no image.
- The DOM is built by `dom.js` (`el(tag, attrs, ...children)`, `replace`, `$`), with no `innerHTML`
  carrying data from the server or the disk. `$` fails loudly when the markup changed.
- `icons.js` embeds the Lucide icons used (gear, help, back, close, copy, microphone) as
  SVG, with the ISC license in the header; `data-icon="<name>"` in the HTML receives the SVG on load.

## Modules and views

- **`tauri.js`** is the only place that touches Tauri: `invoke`, `listen` and `version` resolve
  `window.__TAURI__` (the `withGlobalTauri`) on every call, so tests can inject the mock first.
- **`vocabulario.js`** is a byte-for-byte copy of `web/src/lib/vocabulario.js` (the shared state
  vocabulary, [frontend-web.md](frontend-web.md)); the upload queue takes from it the labels and
  the tone of the device states (Gravando, Aguardando envio, Enviando, Enviada, Falhou o envio), and
  a failed upload shows the `last_error` as text on its own row (`.queue-error`), not only in the
  `title`. Change the text in the web and copy the file; never edit the copy.
- **`main.js`** registers the views, one `<section data-view>` each, and only one is visible. It
  applies the theme, handles the window keys and queries `status`, `recordings` and `recent` every
  1 s (and on the `status-changed` event); a failure of `recent` keeps the last panel and does not
  stop the rest from drawing. Without a credential (`connection: first_run`), the window stays on
  the first run, and the window keys do not apply. `keyring_unavailable` is not one: the window
  stays as it was, with the reason in the notice, and the Server tab follows the state while open.
- **`views/*.js`** export `mount(section, app)`, which returns `{ enter?, leave?, refresh? }`:

| View | DS frame | What it shows |
|---|---|---|
| `home` | Main window, Voice note, Automatic recording, After an update | the Recentes panel at the top, status line, record, "Nova nota" and "Importar arquivo…", meter and markers, per-app policy, meeting question, the forgotten-recording question (`#guard`: "Still recording?", the reason and the minutes left, with Keep recording and Stop now, from `status.pending_guard` and the `answer_guard` command), Split recording (`#split`, beside the marker while a meeting — never a voice note — is recorded, with its shortcut, calling `split_recording`), the meeting change question (`#split-question`: "Parece outra reunião", the new meeting's title and "Dividir a gravação?", with Dividir and Manter, from `status.pending_split` and the `answer_split` command), upload queue and account |
| `first-run` | First run | known servers, fingerprint check, e-mail and password, and under "Avançado" the pairing code and the address |
| `import` | Import file | the date read from the chosen file with its origin and the conversion progress; the drop area takes a dragged file or opens the picker again |
| `settings` | Settings · Meetings, Audio, Storage, Server | the tabs, in this order: Geral (Aparência, Início and Avisos; opens by default), Reuniões (detection and per-app policy, with the automatic stop, "When the meeting changes" — a `.seg` with Pela origem, Dividir, Perguntar and Ignorar saved as `on_change`, with a hint for the chosen one — and the "Stop forgotten recordings" `.switch` with three `.seg` groups — after the meeting ends 3/5/10 min, without voice 10/15/30 min, longer than 2/4/8 h, each with Never — hidden while it is off), Áudio, Ditado, Armazenamento, Pasta, [Integrações](#the-integrations-tab) and Servidor; `app.go("settings", { tab })` opens another |
| `shortcuts` | — (help menu) | the sheet with the global shortcuts and the window ones |

- **Theme.** "Aparência", in the Geral tab, chooses Sistema (the default), Claro or Escuro
  (`theme` in the config, which `status` also carries). In Sistema, `data-theme` on `<html>`
  follows `prefers-color-scheme`, as the DS readme asks, and tracks the system change with the app
  open; Claro and Escuro override the system. The DS only has dark under `data-theme="dark"`, so
  the attribute is always written.

## Recent panel

- The top of the main view, right below the brand line and before the status line, holds the
  **Recentes** panel (`#recent`, built by `recent.js`): the account's last N recordings that
  the `recent` command delivers ([desktop-deteccao-e-sync.md](desktop-deteccao-e-sync.md) §Recent
  recordings panel). N comes from Configurações → Geral → "Gravações recentes na janela" (Ocultar,
  3, 5 or 10; 5 by default); Ocultar hides the panel.
- **Two rows in Geral, one per place.** Right below, "Gravações recentes no menu da bandeja"
  (`#recent-tray-count`: Ocultar, 1, 3 or 5; 1 by default) saves `tray_recent_count`
  immediately, separate from the window; the labels say "na janela" and "no menu da bandeja" so
  the difference is clear. The menu itself is native, built in Rust
  ([desktop-gravacao.md](desktop-gravacao.md) §App and tray).
- **Compact for 520 × 600.** A one-line header (the "Recentes" kicker and, when there are any,
  "N precisam de você" in `.badge-warning`) and one row per recording in a three-column grid:
  the title with an ellipsis (without a title, the short date "dd/mm hh:mm"), the state `.badge`
  and the `btn-sm` action. A second `.recent-detail` line only appears when there is something
  to say: the transcription's `<progress class="progress">` with the % as text, the waiting
  sentence (`fraseDaEspera`), the reason (`motivo`) or an action's error.
- **Vocabulary labels.** Rust delivers the phase; `recent.js` takes the labels from
  `vocabulario.js`: `ESTADOS_APARELHO` on the device, `ESTADOS_SERVIDOR` for queued and ready,
  the `andamento` of `ETAPAS` ("Transcrevendo", "Resumindo"), and the outcome texts ("Resumo
  pronto", "O resumo falhou", "A transcrição falhou", "Pronta sem resumo"). An unknown state
  becomes "Precisa de você", with the step, the code and "resolva no web".
- **Alerts as text.** A row with an alert carries `.recent-alert`, the reason as text on the
  second line and the action that resolves it: **Abrir no web** (`open_recording`) or **Tentar
  agora** (`sync_now`). State is never conveyed by color alone.
- **Copiar resumo** (with the copy icon) calls `copy_summary`; the feedback ("Copiado" on the
  button and "Resumo copiado em Markdown." in a `role="status"`, or the error) stays on the row for
  2.5 s, kept by key so it survives the redraw every second. On entering, the main view calls
  `recent_refresh` so the panel does not wait for the next round of polling.

## Shortcuts

- **Global**, registered in Rust (`shortcuts.rs`, without JS permission): toggle recording,
  new note (which also stops the note in progress), marker (only with an active recording) and
  split recording (only while a meeting is recorded).

| OS | Record | New note | Marker | Split recording |
|---|---|---|---|---|
| Windows and Linux | `Ctrl+Alt+R` | `Ctrl+Alt+N` | `Ctrl+Alt+M` | `Ctrl+Alt+S` |
| macOS | `⌘⇧R` | `⌘⇧N` | `⌘⇧K` | `⌘⇧D` |

  The DS's `Ctrl+Shift` would steal everyday shortcuts, because the registration captures the key
  system-wide: `Ctrl+Shift+M` is Teams mute, `Ctrl+Shift+N` Chrome's incognito window and
  `Ctrl+Shift+R` reload without cache. On ABNT2, AltGr (`Ctrl+Alt`) does not use R, N or M. On the
  Mac, `⌘⇧M` is Teams mute, and `⌘⇧S` is Save As in every app, so Split is `⌘⇧D`.
- The shortcuts live in `config.json` (`shortcuts: {record, note, marker, split}`; a file from
  before Split gets its default) and change under Áudio →
  "Alterar", which captures the next combination in the window. The text is validated by
  `Shortcut::from_str` on save.
- **Three modes per session**, which the Áudio tab explains in one line (`ShortcutMode` in the
  `SettingsView`):

| Mode | When | How the shortcut arrives |
|---|---|---|
| `global` | X11, Windows, macOS | `tauri-plugin-global-shortcut`; a registration failure becomes "Em uso por outro app" (another app holds the combination) or "Indisponível nesta sessão" (the plugin did not start) |
| `portal` | Wayland with `org.freedesktop.portal.GlobalShortcuts` (KDE, GNOME 48+) | `ashpd`: one session with the four shortcuts, the preferred trigger in the XDG format (`CTRL+ALT+r`) and the `Activated` signal; the system may ask for confirmation. Registering again closes the previous session |
| `system` | Wayland without the portal (GNOME 46) | the shortcut belongs to the system and calls `eclume-desktop --alternar-gravacao`, `--nova-nota`, `--marcador` or `--split-recording`; the single instance (`tauri-plugin-single-instance`) hands the flag to the open instance, and with no instance the app opens and performs the action. On GNOME, "Criar atalhos no GNOME" writes custom-keybindings at `…/custom-keybindings/eclume-<ação>/` (name "eclume · …", combination in the GTK format, `<Control><Alt>n`); creating again only rewrites them, removing does not touch the person's own shortcuts, and once they are created each registration rewrites them with the current combinations and executable (the AppImage, when it runs from one). Outside GNOME, the tab shows the command for each action. Without the system shortcut, the line says "Crie o atalho no sistema" |

  In a Wayland session the app starts in `system` and moves to `portal` when the portal answers.
  The button and the tray work in every mode.
- **Window ones**, through `keydown` in JS: `Ctrl/⌘+O` import, `Ctrl/⌘+,` settings,
  `Ctrl/⌘+/` shortcuts and `Esc` goes back to the main view. "Importar arquivo…" and `Ctrl/⌘+O`
  open the system file picker directly (`tauri-plugin-dialog`); once a file is chosen, the
  `importar` view opens with it, and cancelling leaves the window where it was.

### Dictation shortcuts

- **One shortcut** (spec 902). `Ctrl+Alt+1` (`DictationAction::Raw`, id `dictate-raw`) dictates, and
  the text is pasted as it came: the app has no template, and the dictation window opens from the
  tray menu. An id the app does not have, such as the `dictate-2` to `dictate-9` and
  `dictate-window` of 0.13 and before, is dropped when `config.json` is read, never refused:
  refusing it would lock the settings of whoever had changed one. The combination lives in `config.json`
  (`dictation: {enabled, paste_key, history_size, restore_clipboard, notify_ready, indicator,
  sounds, sound_volume, shortcuts}`; `shortcuts` holds the combination only when the person changed it, a file from before
  dictation gets every default, and one from before the booleans gets them `true`) and changes in
  Settings · Ditado, with the same capture as the meeting ones; the tab also carries the
  "Restaurar a área de transferência", "Avisar quando o ditado ficar pronto" and "Mostrar o
  indicador durante o ditado" switches, the "Tocar sons no ditado" switch
  (`dictation.sounds`, on by default) and the "Volume dos sons" select (`dictation.sound_volume`:
  low by default, medium, high; off while the sounds are)
  ([desktop-gravacao.md](desktop-gravacao.md#dictation)). A combination that repeats a
  meeting shortcut is refused on save.
- **Hold to talk.** In `global` mode the plugin's `Pressed` starts and `Released` stops; the portal
  does the same with `Activated` and `Deactivated`. A hold shorter than 400 ms is a tap and the
  shortcut then works as start/stop. Key auto-repeat is ignored.
- **Control surface** (`system` mode, and the GNOME Shell extension of spec 435): the single
  instance takes `--dictate-start`, `--dictate-stop`, `--dictate-toggle`,
  `--dictate-cancel`, `--dictate-retry` (send the kept undelivered clip again) and `--dictate-window`.
  Start and toggle still accept the slot of 0.13 and before, 1 to 9, and any of them is the one
  dictation, because GNOME Shell runs the extension it loaded until the next log-in. The GNOME
  shortcut is written as the `eclume-dictate-raw` custom keybinding calling `--dictate-toggle`, and a
  registration drops the other `eclume-…` ones it no longer has, never another program's. There is no D-Bus name on the
  app: the extension calls it through this command line, and it answers the extension's own bus
  name (below).
- **Window.** A second Tauri window labelled `dictation` (frameless, always on top, 420 × 520, near
  the clock), with the session state and the local history (copy, paste again). `Esc` cancels a capture or closes it. A
  history entry is a block of text, not a settings row (`.dictation-entry`): the text spans the
  window in the body font at regular weight and wraps by word, with the
  actions below it — the settings `.list-row` grid would squeeze it beside the actions.
- **Indicator** (spec 627). A third Tauri window labelled `dictation-indicator` and titled exactly
  `eclume · ditado · indicador` (the page's `<title>` is the same; the title is the contract with
  the GNOME Shell extension, below), 320 × 64, frameless, always on top, on every workspace, out
  of the taskbar, without shadow, `focused(false)` and `focusable(false)` (GTK `accept-focus` off
  on Linux, `WS_EX_NOACTIVATE` on Windows) and `accept_first_mouse(true)`, so the ✕ works with
  one click. It joins the `default` capability with `core:default` only. It never takes the
  focus, because the paste key goes to whatever has it: on Windows it is shown and hidden through
  `user32` `ShowWindow(SW_SHOWNOACTIVATE / SW_HIDE)` and `SetWindowPos(HWND_TOPMOST,
  SWP_NOACTIVATE)`, never tao's `show()` (which activates after the first show).
  - **Where it is available.** Windows, macOS and Linux X11; on Linux Wayland only on GNOME with
    the extension answering `Version >= 3` (`gnome_extension::version()`; a positive read holds
    for the process, a negative one is asked again on the next dictation). Any other Wayland gets
    no indicator: the tray and the notices stay. With `dictation.indicator` off (the switch,
    default on) or dictation off, it never appears.
  - **Lifecycle.** Built hidden once, off the main thread — at start-up when it will be used, else
    on the first dictation — so the first dictation does not wait for the web view. The first
    `dictation-changed` out of idle shows it; geometry and visibility run in `run_on_main_thread`.
    Placement uses the primary monitor's work area: on GNOME X11 centred 8 px under the top bar
    (the extension's gap), on Windows bottom right with a 12 px margin (above the taskbar clock),
    elsewhere top right with 12 px; on GNOME Wayland the extension places it. A window that
    cannot be built is logged and gives the dictation back to the notices (spec 637): that
    dictation raises them as if the indicator were off, and the later ones do not build it again
    until the app restarts, because a web view that fails to build fails the same way again. The
    decisions (availability, placement, which notices it replaces, the build failure) are pure
    functions in `indicator.rs`.
  - **The page** (`dictation-indicator.html`, `js/dictation-indicator.js`, the
    `.dictation-indicator` block of `app.css`) listens only to `dictation-changed`,
    `dictation-level` and `dictation-outcome` and sets `data-state`: `opening` (grey dot),
    `listening` (a `--color-rec` dot, 12 square bars lit by `round(level × 12)`, an `m:ss` timer
    from `listening_since_ms`), `data-silent` after 3 s with every level under
    0.05 ("Nada ouvido: confira o microfone"), `data-countdown` in the last 15 s (the timer then
    shows the time left), `transcribing`, `loading_model`, `pasting`, then the result: `pasted`,
    `copied` (with the paste key), `no_speech`, `failed` (with the message).
    The ✕ calls `dictation_cancel`. When the outcome carries `retry` (a clip was kept, spec 628), a
    result button calls `dictation_retry`: "Tentar de novo" on `failed`, and "Desfazer" on a
    `cancelled` result, which is then shown for 5 s instead of hiding at once (a cancel that kept
    nothing still hides at once); the button goes away on click and the session's next status clears
    the result. The theme follows the system (`prefers-color-scheme`).
  - **Hiding.** The page keeps the result on screen — Pasted 1.5 s, Copied 5 s, No speech
    3 s, Failed 6 s, Cancelled at once (5 s when it offers "Desfazer") — then calls
    `dictation_indicator_hide`, which hides it only while the session is idle (a new dictation
    keeps it). Rust also hides it 8 s after idle, guarded by a show counter, so a page that never
    loaded cannot leave it on screen.

### GNOME Shell extension

On GNOME 46 or newer in Wayland an app hears no key release, cannot type into another window and
cannot place its own, so `desktop/gnome-extension/` (uuid `dictation@eclume.holetz.github.io`,
`shell-version` 46 to 51, no network) does it inside the Shell. The `.deb` installs it under
`/usr/share/gnome-shell/extensions/`; the app runs `gnome-extensions enable` at start while the
integration is on ([the Integrations tab](#the-integrations-tab)), and Wayland only loads it after one
log-out and in. The AppImage does not carry it.

- **Binding.** The extension reads `dictation.enabled` and `dictation.shortcuts` from the app's
  `config.json` (`$XDG_CONFIG_HOME/io.github.holetz.eclume/`), with the app's default
  (`dictate-raw`, `Ctrl+Alt+1`; any other id is ignored), and watches the file, so a changed
  combination applies without a new session. It is taken with the Shell's accelerator grab
  (`global.display.grab_accelerator`); a combination another component owns is skipped with a
  warning. An invalid combination is left out, never replaced by another key. The grabbed
  accelerator is then allowed in the Shell's keybinding filter for the normal, overview and popup
  action modes (`Main.wm.allowKeybinding`, as the Shell's own D-Bus `GrabAccelerator` does), and
  reset to no mode before it is ungrabbed: the Shell drops every non-builtin binding that is not
  allowed for the current mode, so without it `accelerator-activated` never fires.
- **Hold to talk.** Key down runs `eclume-desktop --dictate-start`; key up runs
  `--dictate-stop`; `Esc` during the hold runs `--dictate-cancel` (spawned without a shell). Release is not reported to a binding, so while one
  is held the extension takes a modal grab and listens for the key coming up, polls the modifier
  mask every 50 ms as the second witness, and a 305 s watchdog ends any hold: the grab never
  outlives a dictation. The decisions are a pure state machine (`lib/hold.js`), proved in
  `desktop/ui-tests/gnome-extension.spec.ts`. A tap shorter than 400 ms becomes a toggle in the
  app, as for any hold.
- **Interface for the app.** Session bus name `io.github.holetz.eclume.Shell`, path
  `/io/github/holetz/eclume/Shell`, same interface name: `Paste(s key) -> b` types a paste key id
  (`shift-insert`, `ctrl-v`, `ctrl-shift-v`) through a virtual keyboard into the focused window,
  and `Version` is `3` (`1` also had `SetState`, which fed the panel button removed in spec 462;
  `3` means the indicator anchoring and focus return below are present, so the app reads
  `Version >= 3` to know the dictation indicator is safe on GNOME Wayland).
  The app calls `Paste` with `gdbus` (`gnome_extension.rs`) before its own injection. The
  extension absent, or answering `false`, leaves the text on the clipboard with the notice.
- **Single owner of the keys.** With the extension present the app writes no dictation custom
  keybinding in GNOME (one already written is dropped on the next registration) and the
  Ditado tab reports the dictation shortcut as registered.
- **The app's dictation indicator.** The app's indicator window (Tauri label
  `dictation-indicator`) is recognised by its title, exactly `eclume · ditado · indicador`, the
  only contract between the two. GTK3 on Wayland ignores the app's own placement, keep-above and
  no-focus flags, so on `map` and `window-created` the extension moves it to the primary
  monitor's work area, horizontally centred right under the top bar (where the clock is) with an
  8 px gap, calls `make_above()` and `stick()` (every workspace), and follows
  `notify::focus-window`: when the indicator takes the focus it gives it back
  (`focus(global.get_current_time())`) to the last focused window that is not the indicator and
  still exists, because the paste key goes to whatever has the focus. Under a hold the modal grab
  is active, so the return waits for the grab to end (right after `_endGrab`) instead of fighting
  it. The decisions are pure (`lib/indicator.js`), proved in
  `desktop/ui-tests/gnome-extension.spec.ts`; the handlers are disconnected in `disable()`.
- **No indicator of its own.** The extension draws nothing in the panel: dictation is part of
  the eclume app, so its state and its "Abrir a janela de ditado" and "Cancelar o ditado" items
  live on the app's tray icon ([desktop-gravacao.md](desktop-gravacao.md#app-and-tray)), the
  same on every system, and the live state is the app's own indicator window (above). A window titled `eclume · ditado` is moved under the panel at the top
  right of the primary monitor whenever it is mapped.
- **A new extension needs a new session.** GNOME Shell keeps the extension code it loaded at
  log-in; a package that changes the extension takes effect only after a log-out and in, and
  until then the old code runs (the dead shortcut of spec 462 was the 0.9.0 extension still
  loaded under 0.9.1). The extension's `metadata.json` `version` goes up with every change to it.
- **A GNOME version is declared only after the extension ran on it.** The Shell refuses to load an
  extension whose `shell-version` does not name it (`state` 4), and that check stays on: it is what
  keeps untested code out of a person's session. Before adding a number, read the
  [porting guide](https://gjs.guide/extensions/upgrading/gnome-shell-51.html) of that version, add its
  Fedora release to `desktop/scripts/gnome-shell/prove.sh` and run
  `bash desktop/scripts/gnome-shell/prove.sh <version>` (on the host, only with the owner's word:
  [host-setup.md](../../project/host-setup.md#a-session-on-the-host-itself)). It loads the real
  extension in a headless Shell, in a container of its own, and uses it: the key grab through
  Mutter's RemoteDesktop keyboard (desktop, overview and open menu), `Paste` into a GTK 3 window,
  the two windows' placement and the focus, a changed key, off and on. Loading without an error is
  not enough: a function the Shell
  removed fails only when it is called. It does not cover a real keyboard, a GPU, several monitors,
  scaling or the lock screen. Each container has 1500 MB of memory with no swap, a scenario that
  takes more than 300 s (`ECLUME_GNOME_TIMEOUT`) fails, a container that cannot be removed ends the
  run, and Ctrl+C removes the container and ends the run with an error; the script does that itself, by
  force, because the first process of a container may ignore a signal. A test in
  `desktop/ui-tests/gnome-extension.spec.ts` fails when `metadata.json` and the script name different
  versions. GNOME has a new version in March and in September; nothing warns about it yet, and a
  release does not wait for it.

### The OpenCode plugin

`desktop/opencode-plugin/` (spec 760) is an OpenCode Desktop GUI plugin that dictates into the
OpenCode prompt: the eclume server transcribes, and the **raw** text lands at the prompt's caret,
for the person to review — it is never sent. It reaches the server only through the desktop binary,
so it holds no credential and opens no port, and the server's internal CA keeps working through the
app's pinned transport.

- **Files.** `plugin.toml` (id `eclume-dictation`, `contract = "1.22"` — `Process.WriteBytes`; the
  audio capture is 1.15 and `Composer.InsertText` 1.14 — and `capabilities = ["microphone",
  "process"]`), `init.js` (the window half), `lib/dictation.js` (the pure logic: the binary's
  arguments, handing it the clip, reading its answer, the 300 s ceiling and the toggle/cancel state
  machine, proved by
  `node --test desktop/opencode-plugin/tests/` in the `desktop` pillar), `icons/microphone.svg` and
  `config.js`, which exports `{ binary }`: the development copy names `eclume-desktop` on `PATH`.
  Every file but `config.js` and `tests/` is embedded by `FILES`; the same tests fail on one that is
  missing from it.
- **Icons.** A plugin's own `icons/<name>.svg` goes by its file name and wins over the host's;
  a name OpenCode has no icon for draws a default one (a folder), with no error. The host has no
  `microphone`, so the plugin ships it: Lucide `mic`, stroke in `currentColor`, square caps, ISC
  notice in `plugin.toml`. The host sanitizes the SVG and falls back to the default icon on one it
  refuses, so it holds plain `path` shapes only. A test fails on a named icon that is neither the
  plugin's own nor in `tests/host-icons.js`, the host's names as of OpenCode 2.6.6.
- **Installation.** At startup, beside `gnome_extension::enable_in_background()`, the app runs
  `opencode_plugin::install_in_background()` (`desktop/src-tauri/src/opencode_plugin.rs`), unless the
  person turned it off in [the Integrations tab](#the-integrations-tab): with an
  OpenCode config folder (`$XDG_CONFIG_HOME/opencode`, else `~/.config/opencode`, on every
  platform) it writes the files embedded at build time into `plugins/eclume-dictation/` there, plus
  a `config.js` naming its own executable (`$APPIMAGE` for an AppImage, whose mounted path changes
  on every start), each through a temporary file renamed into place and **only when its content
  differs**. Without that folder it writes nothing, and a development build skips it, as autostart
  does. No `opencode.jsonc` is edited: OpenCode Desktop discovers the folder.
- **Approval.** OpenCode Desktop asks the person once to approve "eclume dictation" with its
  `microphone` and `process` capabilities, and again whenever a file's hash changes — an app update
  that changes the plugin or the executable path. Uninstalling the app leaves the folder behind.
- **Interaction.** The command "eclume: Dictate into the prompt" (palette, and the keybind
  `mod+shift+e`, rebindable in OpenCode's Settings › Shortcuts and active while the prompt has
  focus) toggles: press to record, press again to transcribe. The composer pill is one clickable
  capsule with no popover (spec 768, after qonto/opencode-dictation): `Dictate` with the plugin's own
  `microphone` icon starts; `Dictating 0:03 · Ctrl+Shift+E to stop` (the effective keybind from
  `Commands.Keybind`, else "click to stop") stops, its icon `waveform` in `success` tone while the
  capture's `Level` passed 0.01 in the last second, else `dash` in `warning` tone titled "No sound
  from the mic"; `Transcribing…` with a `pencil-line` icon cancels, and reads `Loading the model…`
  after 2 s when the warm-up said the model was loading. "eclume: Cancel dictation"
  (palette, no keybind) cancels too: a recording is stopped unsent, a running binary is killed and its
  answer ignored, and nothing is inserted (a clip of 5 s or more is kept, see below). There is no hold-to-talk: a pill takes a click or a
  popover, not both, and a command fires on keydown only. Nothing starts without a prompt on
  screen; a recording stops by itself at 300 s (16 kHz mono WAV, 9.6 MB, under the server's 10 MiB
  body; the host captures up to 600 s), and a clip under 0.3 s is refused with "Too short" without running the binary.
- **Warm-up.** When a recording starts, the plugin also spawns `<binary> --dictate-stdin --warm-up`,
  so the server loads the model while the person speaks
  ([dictation.md](../api/dictation.md#the-model-that-is-not-loaded)). Nothing waits for it and any
  failure of it is dropped; its answer only names a long wait. The process belongs to no dictation: it
  is kept out of the variable a cancel kills, no limit of a dictation reaches it, and the host ends it
  at 15 s. `tests/dictation.test.js` runs `init.js` over a fake host to prove that a cancel, a clip the
  host never takes and the answer limit kill the dictation's process and never the warm-up's, and the
  reverse.
- **Every dictation ends.** On top of the host's 400 s process timeout the plugin keeps its own
  limits: 5 s for `StopAsync` (then `Cancel`, "The microphone did not stop in time"), 5 s for the
  host to take the clip (then `Kill`, "OpenCode did not pass the recording to the eclume app: try
  again.": the server was never asked, so the message does not blame it) and 405 s for the binary's
  exit (then `Kill`, "The eclume server took too long to answer"). The last two follow the server's
  wait for a cold load, in the [order](../api/dictation.md#time-limits) a test pins. The pill returns to `Dictate` in
  a `finally`, whatever happened. A dictation kills and clears only its own process, so a cancelled
  one that ends late never touches the next. Each step writes a `console.debug` line to the
  plugin console (`[eclume-dictation] stop requested`, `capture stopped in <ms> ms, <bytes> B`,
  `clip <accepted|refused|failed|stopped> in <ms> ms tries=<n>, <bytes> B`,
  `binary exited in <ms> ms code=<n>`, `warm-up exited in <ms> ms code=<n> loading=<bool>`, the
  cancels and timeouts), never the audio or the text.
- **The kept clip** (spec 790). The last clip that was not delivered stays **in memory only**, one
  at a time (at most 9.6 MB), for 10 minutes, as the app keeps its own
  ([desktop-gravacao.md](desktop-gravacao.md)). It is dropped when its text is delivered, a new
  recording starts, a newer clip replaces it, the person runs "eclume: Drop the kept recording", the
  time passes or the plugin is disposed (`ctx.Disposing`); closing OpenCode ends the process that
  holds it. Dropping it while it is being sent again stops that send: its text is not inserted and
  nothing keeps the clip again (the app has no drop to follow). A second composer pill, hidden unless a clip is kept and no dictation runs, and the
  command "eclume: Send the last dictation again" send the same bytes through the same
  `--dictate-stdin`, with a warm-up, only when asked and never twice at once. What a failure means
  (`retryKind` in `lib/dictation.js`) follows the code and, for one the plugin does not list, the
  HTTP status the binary printed with it (or names in `http_<status>`):
  - **Nothing is kept** where the same clip would be refused again: too long, not audio, empty, no
    speech, quota used up, `not_found` (a server with no dictation route), `method_not_allowed`,
    `validation_failed` and any other 4xx but 401, 403, 408 and 429. The toast says so.
  - **Kept, and offered only after a fix** (`Recording kept`, warning tone): no sign-in, no server,
    certificate changed, credential or config unreadable, binary missing, 401 and 403
    (`quota_exceeded` apart). A code of these with no text of its own reads as its status.
  - **Kept** (`Send again`): everything else, a code the plugin does not list that came with no
    status (an app from before it printed one) and a prompt closed before the text arrived
    included. A failed send keeps it for a new 10 minutes.
  - **Cancelled** (`Send cancelled dictation`): a cancel of 5 s or more, while recording or
    transcribing, and any cancelled re-send.
- **`--dictate-stdin`.** The plugin spawns `<binary> --dictate-stdin` (no shell, a 400 s timeout),
  and writes the WAV to its stdin with `WriteBytes(wav, true)`. **A write before the process has
  started is dropped**: `Process.Spawn` only queues it, and until the host starts it `WriteBytes`
  returns `false`, keeps no byte and leaves a stdin nobody writes to or closes (OpenCode 2.6.6 and
  2.6.7, [anomalyco/opencode#74852](https://github.com/anomalyco/opencode/issues/74852)). Once the
  process runs, the call writes the bytes and closes stdin. So the plugin never ignores the result:
  it repeats the write every 50 ms until it returns `true`, for at most 5 s, and stops as soon as
  the dictation is cancelled or the binary exits. The binary does not wait for EOF on a WAV either:
  it reads the 12-byte RIFF header and then exactly the length it declares
  (`size + 8`), refusing a declared length over 10 MiB before the body; any other input is read to
  EOF. The mode (`desktop/src-tauri/src/dictate_cli.rs`) runs before the Tauri builder and the
  single-instance hand-off, so it never reaches the open app: it refuses a clip over 10 MiB, reads
  `config.json` and the stored credential as the app does
  (never repairing or rewriting them), sends `POST /api/v1/dictation/transcriptions` as
  `audio/wav` with no template and no retry (`Client::for_dictation`), and prints one JSON line on
  stdout: the `DictationTranscription` fields with exit 0, or `{"error": "<code>"}` with exit 1,
  where `"status": <number>` goes beside the code whenever the server answered.
  The codes: `not_signed_in`, `no_server`, `ca_changed` (a pinned call that never reached the
  server, and the served CA is another), `audio_too_large`, `empty_audio`, `config_unreadable`,
  `credential_unreadable` (the keyring is locked, not answering, or the person did not allow the read), `no_config_dir`, `stdin_unreadable`, `client_unavailable`,
  `unreachable`, the server problem's own `code` (`rate_limited`, `quota_exceeded`,
  `audio_too_long`, `dictation_unavailable`, …), else `http_<status>`. It starts no logger.
- **`--dictate-stdin --warm-up`.** The same mode with no clip: it never reads stdin, sends
  `POST /api/v1/dictation/warm-up` with a 10 s timeout and no retry (`Client::for_warm_up`), and prints
  `{"model": "<state>"}` with exit 0, or the same `{"error": "<code>"}` with exit 1. It is a second
  flag because a binary from before it reads only the first: spawned without a stdin it answers
  `empty_audio` and never reaches the network, while an unknown flag alone would open the app's window.
- **What lands.** The plugin reads only the last stdout line and never stderr, inserts `text`
  (never `rewritten_text`; a `rewrite_error` is ignored) with `Composer.InsertText` and gives the
  prompt the focus. Every failure is a toast; a missing binary reads "The eclume app was not
  found". Neither side logs the audio or the text ([dictation.md](../api/dictation.md#privacy)).

### The browser extension

At each start, beside the OpenCode plugin, the app installs the browser extension or brings it up to date in the
browsers that take it ([browser-extension.md](browser-extension.md#installed-by-the-desktop-app)). It runs off the
startup thread and a failure never stops the start. `Config.browser_extension` (default `true`, including in a config
from an earlier version) turns it off, in [the Integrations tab](#the-integrations-tab). The command
`browser_extension_folder` unpacks the extension, shows the folder in the file manager and returns its path.

**Turning it off deletes the calls not sent**, with the extension, at the browser's next start. The browser writes its
profile some seconds after a change, so the state follows with that delay.

## The Integrations tab

Configurações → Integrações (`#integrations`, `views/integrations.js`), also opened by "Integrações" in the help menu:
one row per program eclume connects to, with a line per place it lives in, the line's state and next step, and the one
action that fits.

- **One entry per integration.** `INTEGRATIONS` in `desktop/src-tauri/src/integrations.rs` holds the id, the function
  that reports and the function that turns on or off. The window draws any entry from the same shape and takes its
  title, description, states and notes from `integrations.*` in the catalogs, by id: adding one is that entry and its
  strings.
- **Commands.** `integrations` returns `[{ id, action, confirm, lines }]`; `set_integration` `{ id, enabled }` saves
  the preference, applies it at once and returns the same; `open_extension_page` opens `<web_url>/extensao?origem=app` ([the page](browser-extension.md#the-package)). A line is
  `{ id, name, state, note, reason, version, page, connect, folder }`.
- **States.** `not_found`, `installed`, `not_installed`, `restart`, `approval`, `disabled_in_browser`,
  `disabled_in_gnome`, `off`, `failed`, `unavailable`, `manual`, `by_hand`, `duplicated` and `removed`. A state is what
  the app can read: whether OpenCode approved the plugin is not one, and the installed line says OpenCode asks after
  every change. **Every `failed` line has a note that says what happened and what to do**, plus the reason when there
  is one.
- **What "installed" means for a browser.** A profile's `Preferences` lists the app's copy and does not record it as
  turned off. `disable_reasons` with something in it (seen in Chromium 153 on an extension turned off by hand) or, in
  earlier versions, `state` 0 is `disabled_in_browser`. It says nothing about the copy working, and the browser writes
  the file some seconds after a change.
- **The window.** The action of the whole integration sits by its title. Only the integration being changed waits, and
  a button that just swapped is deaf for 600 ms, so a double click acts once. Readings are one at a time, with a loading
  line, every 3 s while the tab is open; a good reading clears the message of a failed one, and leaving and reopening
  the tab reads again. A change of state is said in a polite live region. In Rust, a program of GNOME that does not end
  in 5 s is killed.
- **Off is kept.** `browser_extension`, `opencode_plugin` and `gnome_extension` in `config.json`, all `true` by
  default, are read at every start, so an update does not turn an integration back on.

| Integration | Lines | Turning it off |
|---|---|---|
| `browser_extension` | on Linux, each browser found; on Windows and macOS, Edge, Chrome (by hand) and Firefox are listed without being looked for, and the lines say so. Firefox is `unavailable` until there is a signed package. A copy loaded by hand is `by_hand` also when off | removes the app's package and entries from `External Extensions`; asks first (`confirm`) when a browser has the app's copy or a profile that could not be read, or, without a readable signing key, the app's files in its folder, because the browser deletes the unsent calls. No action where no browser takes it from the app |
| `opencode` | one | removes the files the app wrote in `plugins/eclume-dictation/` and the folders it leaves empty. With another `config.js` the folder is a copy the person made and stays; a linked folder stays and the row says so |
| `gnome` | one, and no row outside GNOME on Wayland | `gnome-extensions disable`; the package's files stay. The state comes from the Shell's `GetExtensionInfo`; off, the start runs nothing, so what the person enables in GNOME stays |

In `gnome`, `approval` is a session that began before the files arrived (log out and in), `restart` one still
running an earlier interface `Version`, and a GNOME the extension does not declare (`OUT_OF_DATE`) is `unavailable`
whatever the preference. The Shell reads `metadata.json` at log-in only, so after an update that adds the running
version it still answers `OUT_OF_DATE`: the app compares the files with `ShellVersion`, and then it is `approval`. After a change the dictation shortcuts are registered again.

## Window on Linux

- The title bar is the native one. On Wayland, tao up to 0.35 covered the GTK HeaderBar with an
  `EventBox` above the buttons, and minimize and close did not receive the click until the window
  was reallocated (tauri-apps/tauri#13440); that is why `Cargo.toml` pins Tauri at 2.12 or later,
  which brings tao 0.37 with the fix. There is no custom title bar on any system.
- Closing hides the window (the app stays in the tray), as on the other systems.

## Start with the computer

- The Geral settings tab has the **Iniciar com o computador** switch (`#start-with-the-system`, in
  the "Início" section, before "Avisos"), **on by default** and saved immediately like the others.
- The preference is `Config.autostart` (default `true`, including in a config from an earlier
  version). The app **reconciles** the system registration with it on every launch and every save
  (`reconcile_autostart`), instead of registering once: a path that changed fixes itself, and
  whoever turned it off stays off after reopening or updating. A development build
  (`debug_assertions`) does not register, and a system failure only goes to the log.
- Started by the system (`--autostart`), the app comes up **in the tray only**: the window starts
  hidden and only opens from the tray item or a shortcut.

## Help and updates

- The help icon opens a `.menu`: "Primeiros passos" (the `first-recording` article) and
  "Permissões de microfone" (`microphone-permissions`), opened at `<web_url>/ajuda/<artigo>`, "Atalhos de teclado", "Integrações", "Abrir a central de ajuda", "Relatar um
  problema…" (opens the logs folder, with the hint "Anexe o eclume.log": the server is local and
  there is no form), "Verificar atualizações" and the version line. Every article the UI asks `open_help` for must exist in
  `web/src/features/help/articles/en/`: the `ui_assets` test extracts the slugs from `desktop/ui/js`
  and fails without the `.md`, and the CI `desktop` filter includes the English articles.
- "Verificar atualizações" opens Settings · General and starts a check in the **Updates** section
  (`js/views/updates.js`), which also has the version and the same button. Every state the app
  publishes has its answer there: up to date, available (notes and Install), downloading, waiting
  for a recording, upload or dictation, installing, installed, password refused (Install stays) and
  failed with a reason ([desktop-distribuicao.md](desktop-distribuicao.md) §Updater in the app).
  Opening Settings checks nothing. The tray has no item: it carries the recording actions of the
  DS frame ([desktop-gravacao.md](desktop-gravacao.md) §App and tray).
- After an automatic update, the main view shows the `.alert-success` "Atualizado para
  X" with the release notes until the person closes it ([desktop-distribuicao.md](desktop-distribuicao.md)).

## Tests

- **`ui_assets`** (`desktop/src-tauri/tests`, in `cargo test`): `eclume.css` and
  `js/vocabulario.js` equal to the web ones,
  no `http(s)://` URL in the UI, the declared fonts present with the `OFL.txt`, no
  `style=""` and `index.html` loading only files that exist. That is why not even a `placeholder`
  carries `https://`.
- **Playwright** (`desktop/ui-tests`, in the CI `desktop` job and on the host): the test itself
  serves `desktop/ui`, aborts and records every outside request and injects `mock-tauri.js`, which
  simulates `window.__TAURI__` with scenarios (`window.__mock.scenario(name)`: idle, isRecording, note,
  markers, guard, split, prompt, queue, titles, wait, recent, updated, wayland, shortcutInUse, empty, pat,
  firstRun, noServer, caChanged) and records each command in `__mock.calls`. `recent` answers in
  every scenario (empty outside `recent`), and `copy_summary` writes the Markdown to
  `__mock.state.clipboard`.
- **`recent.spec.ts`** checks the panel at the top with the configured N, each phase with its
  label and progress, the unknown state as "Precisa de você" with Abrir no web, Copiar
  resumo through Tauri (and the error without copying anything), Tentar agora, Ocultar and the
  absence of horizontal scrolling at 520 × 600 and 380 × 420.
- **`dictation-indicator.spec.ts`** proves the indicator page: the contract title, each stage,
  the level bars, the timer, the countdown, the silence hint, the ✕ calling `dictation_cancel`,
  each result and its linger before `dictation_indicator_hide` (with Playwright's clock), and a
  new dictation during the linger keeping it.
- **`visual.spec.ts`** goes through each view at 520 × 600 and 380 × 420, in the light and dark
  themes, and checks Archivo loaded, no external request, no horizontal scrolling, the square
  corners of the DS pieces and the record button in `--color-rec`; the dictation indicator is
  checked the same way at 320 × 64 while listening, with its dot in `--color-rec`. The screenshots go to
  `desktop/ui-tests/captures/<view>-<size>-<theme>.png` (outside git), for review.
- **In the real window**, `node desktop/scripts/cdp.mjs eval "<expr>"` and
  `node desktop/scripts/cdp.mjs screenshot janela.png` talk to WebView2 through debugging
  port 9229 ([estacao-windows.md](../../project/estacao-windows.md)), with Node 22's native
  `WebSocket` and no dependency.
