# Changelog do app desktop

O que muda no app desktop do eclume (Windows e Linux). A seção de cada versão é a nota do release:
o `deploy/release-desktop.sh` a põe no `latest.json` e o app a mostra no aviso "Atualizado para X".
O formato segue o [Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/) e as versões, o
[SemVer](https://semver.org/lang/pt-BR/); a norma está em
[versionamento.md](../docs/standards/code/versionamento.md).

## [Unreleased]

## [0.14.0] - 2026-12-29

### Added

- An automatic recording of a Teams or Google Meet call in the browser stops as soon as you leave the call, and the next
  call is another recording, even while the browser holds the microphone. It needs the browser extension: in its
  settings, turn on "Stop the app's recording when the call ends" and allow it. Edge and Chromium take the new version
  of the extension when they start (spec 947).

### Changed

- The browser extension leaves out what an organization writes after a speaker's name and no longer shows a sign on the
  page of the call (spec 947).

## [0.13.2] - 2026-12-28

### Fixed

- The browser extension that eclume installs in Edge and Chromium sends the title of a Teams call opened from the
  calendar; before, the call arrived without one. The browser takes the new version when it starts (spec 946).

## [0.13.1] - 2026-12-28

### Corrigido

- A recording no longer stays in the queue because of one of its details. If the server refuses one, such as an
  agenda type deleted in the meantime, eclume uploads the recording without it and says in the queue what was left
  out. An imported file with a very long name uploads with the name cut, and a recording with more than 1000 markers
  uploads with all of them. What was stuck goes up after the update (spec 924).

### Security

- The library that talks to the Linux desktop (zbus) moves to its fixed release, past RUSTSEC-2026-0724: another
  program of the same session could send a message that cut eclume off from notifications, the keyring and shortcuts.

## [0.13.0] - 2026-12-26

### Added

- Settings has an Integrations tab, also in the help menu: the browser extension, OpenCode dictation and the
  GNOME Shell extension, each with its real state and next step, to turn on or off. What you turn off stays off
  after an update (spec 819).
- "Check for updates" in the help menu and in Settings, General: eclume says what it found (up to
  date, a new version with its notes, downloading, waiting for a recording to end, or why it
  failed) and installs at a click (spec 817).
- On Linux, refusing the administrator password no longer brings the prompt back every few minutes:
  eclume asks once, and you can install the version whenever you want (spec 817).
- On Linux, eclume installs the browser extension in Microsoft Edge and Chromium by itself and keeps it up
  to date: open the browser again and connect it. Google Chrome does not allow it and still needs the
  extension loaded by hand. A copy you loaded yourself stays as it is (spec 818).
- A dictation in OpenCode that fails no longer loses what you said: the recording stays in memory for 10
  minutes and "Send again", below the prompt or in the command palette, sends it again. A cancelled one of 5 s
  or more is kept too. It is never written to disk. After the update, OpenCode asks you to approve the plugin
  again (spec 790).

### Corrigido

- Dictation in OpenCode no longer offers to send again a recording the server refuses for good, such as
  to a server that has no dictation, and when the system keyring cannot be read it says what to do. After
  the update, OpenCode asks you to approve the plugin again (spec 874).
- The first screen no longer keeps asking you to sign in once eclume can read its note about the stored
  sign-in again, and that notice now ends in "Sign in to connect" (spec 867).
- On Linux with KeePassXC, one "Test connection" now opens a closed database and asks you to approve eclume,
  instead of needing a second one. And when eclume cannot read its note about the stored sign-in, the first
  screen says why it asks you to sign in (spec 864).
- On Linux, eclume no longer stops uploading when the system keyring restarts: it reads your credential again
  by itself, and the recordings that waited go up. While the keyring is locked or not answering, the window
  and "Test connection" say so, instead of "connected" or "sign in". The uploads never ask for the keyring to
  be unlocked; "Test connection" does. You can sign out while the keyring is locked or not answering: the
  credential left in it is not used again, and eclume deletes it later if the keyring allows it without
  asking you. With nobody signed in, eclume no longer asks for the keyring to be unlocked when it starts. A
  keyring that asks you to approve each app, such as KeePassXC, asks once each time eclume or the keyring
  starts, unless you untick "Remember", and at each dictation from OpenCode, which runs as a process of its own
  (spec 767).
- With the key that signs the browser extension damaged or gone, eclume no longer lets the browser delete
  the installed copy, with the calls it did not send, without asking: turning it off asks first, a lost key is
  not replaced while a browser has, or may have, the copy, and the Integrations tab says what to do (spec 854).
- Releasing the dictation key right after the microphone changes, or comes back, no longer drops what the new
  one captured: the end of the dictation (spec 851).
- The synced folder has the speech again: each `.jsonl` was written with only its first line, the
  recording's data, and none of what was said. The files already in the folder are repaired on the first
  sync after the update, with nothing for you to do; in a large library it may take a while. A transcript
  the app cannot read in full is now reported and tried again, never written empty (spec 803).
- The Dictate button in OpenCode shows a microphone instead of a folder. After the update, OpenCode asks
  you to approve the plugin again (spec 816).
- A recording no longer loses audio when the computer stalls for up to a minute; before, 3 seconds were
  enough, and nobody was told. If a longer stall still loses some, the app says how much, the recording
  gets a marker at that point, and silence takes its place, so your voice and the meeting's audio stay in
  step (spec 821).
- Changing the microphone while the computer is stalled no longer loses the audio recorded up to the
  change (spec 843).
- Hold-to-talk dictation works on GNOME 51: the extension was not loaded there, so the text was not
  pasted and the indicator was out of place. After the update, log out of your session and back in (spec 860).
- Hold-to-talk dictation works on GNOME 49 and 50: the extension was not loaded there, so the text was not
  pasted and the indicator was out of place. After the update, log out of your session and back in. On a GNOME
  version the extension does not support, Settings, Integrations now says what you lose (spec 853).
- A microphone that comes back while the computer is stalled keeps your track in step: the time it was
  away becomes silence, where before it could be skipped (spec 847).
- The marker of audio lost while the computer is stalled stays where the silence is, also when the microphone
  changed during the stall; before, it could land where the audio was already back (spec 857).
- Browser extension 0.1.3, carried by this version: its settings page and popup keep their texts when the
  browser returns no translations right after the install; a successful connection takes away an old "could
  not save" line, and a saved deletion is no longer said to have failed; a failed attempt to connect no longer
  keeps the permission of an address that was not saved, nor gives back that of a saved one; turning a call
  off on the page reaches the icon and the popup at once; a call left after its start went unanswered ends;
  and a speaker with no name is reported even when the caption leaves quickly (spec 811).

### Security

- The audio buffer library (ringbuf) moves to its fixed release, past RUSTSEC-2026-0293; eclume was not
  exposed to the flaw. PATCH (spec 786).

## [0.12.0] - 2026-12-23

### Alterado

- Dictate for up to 5 minutes at a time, in the app (it was 100 s) and in OpenCode (it was 2 minutes).
  It needs a server with contract 2.40.0: an older one refuses a dictation of more than 2 minutes, which
  the app keeps for you to send again and OpenCode does not. After the update, OpenCode asks you to
  approve the plugin again (spec 774).

### Corrigido

- The first dictation after a pause no longer fails while the server loads its transcription model: the
  model starts loading when you start to speak, in the app and in OpenCode, and the dictation waits
  for what is left. While it waits, you read "Loading the model…". It needs a server with contract
  2.40.0; with an older one, dictation works as before (spec 774).

## [0.11.2] - 2026-12-22

### Corrigido

- Dictating into OpenCode no longer ends in "The eclume server took too long to answer" with nothing
  sent: OpenCode dropped the recording when it arrived before the eclume app had started, so the
  plugin now offers it again until OpenCode takes it. If OpenCode does not take it within 5 s, the
  dictation ends and says so. After the update, OpenCode asks you to approve the plugin again
  (spec 773).
- Cancelling a dictation in OpenCode no longer interrupts the next one you start (spec 773).

## [0.11.1] - 2026-12-21

### Corrigido

- Dictating into OpenCode works: the app no longer waits for OpenCode to close the audio stream,
  which it never did, so every dictation used to hang on "Transcribing…" and never reached the
  server. The app now reads the recording up to the length its WAV header declares.
- The OpenCode dictation never stays stuck on "Transcribing…" any more: the plugin gives up on a
  microphone that does not stop within 5 s or an answer that does not come within 75 s, and a click
  on "Transcribing…" (or "eclume: Cancel dictation") cancels. A clip under 0.3 s is refused with
  "Too short" instead of going to the server. The pill now shows "Dictating 0:03 · Ctrl+Shift+E to
  stop", turns green while the microphone hears you and yellow when it hears nothing, and is clicked
  to start and stop; the hold area of its popover was removed (spec 768).

## [0.11.0] - 2026-12-21

### Adicionado

- Dictate into the OpenCode Desktop prompt: when OpenCode is installed, the app adds the "eclume
  dictation" plugin to it (OpenCode asks you to approve it once). Press `Ctrl+Shift+E`
  (`⌘+Shift+E` on macOS) or hold the dictation pill above the prompt and speak. The eclume server
  transcribes, and the text lands at the cursor for you to review, never sent. It uses the app's
  sign-in, and neither the audio nor the text is kept or logged (holetz/eclume#760).

## [0.10.0] - 2026-12-16

### Adicionado

- The dictation reports its progress: when the microphone is really listening (after it opens),
  the live microphone level, the elapsed and remaining time, and the stage (transcribing,
  applying the template, pasting) and outcome. The dictation window now shows the stage and keeps
  Cancel available while the text is being written. The level and outcome events carry no
  dictated text or audio (holetz/eclume#625).
- The GNOME Shell extension (D-Bus `Version` 3) places the dictation indicator window
  (`eclume · ditado · indicador`) centred under the top bar, keeps it above on every workspace and
  gives the focus back to the window the person was dictating into (holetz/eclume#626).
- A small dictation indicator near the clock shows each dictation live, from the first word to
  the result: the microphone level, the time (counting down in the last 15 s), a hint when
  nothing is heard, the template, the stage and how it ended, with ✕ to cancel. It never takes
  the focus. While it is shown it replaces the dictation notifications, except "Texto copiado"
  and failures. It works on Windows, macOS and Linux X11, and on GNOME Wayland with the
  extension (after a log-out and in); switch it off in Settings · Ditado, "Mostrar o indicador
  durante o ditado" (holetz/eclume#627).
- A dictation that failed or was cancelled can be retried without speaking again: the last clip
  that was not delivered stays in memory only (never on disk, nothing on the server) for 10
  minutes. The indicator offers "Tentar de novo" on a failure and "Desfazer" for 5 s after a
  cancel of 5 s or more; the tray has "Tentar o último ditado de novo" and the system shortcut
  path has `eclume-desktop --dictate-retry`. The clip goes when a dictation is delivered, a new
  one starts, dictation is turned off or the app quits (holetz/eclume#628).
- The dictation plays a short sound when the microphone is really listening (rising), when it
  stops (falling) and when it fails or hears no speech (low and double). The sounds are made in
  code, never play while a meeting or voice note is being recorded, and never reach the text: what
  the microphone heard while the start sound played is dropped before sending. Turn them off or
  change the volume (low by default) in Settings · Ditado, "Tocar sons no ditado"
  (holetz/eclume#629).

### Corrigido

- A cancel (✕, Esc or the tray) pressed right after the dictation shortcut is released, before
  "Writing…" starts, is no longer lost: nothing is pasted, and "Desfazer" brings a dictation of
  5 s or more back (holetz/eclume#639).
- Cancelling a dictation while it is "Writing…" now discards it: nothing is pasted, copied or
  saved to the history (holetz/eclume#595).
- Cancelling a dictation while its template is being applied or right before the paste is now a
  cancel: nothing more is pasted, and "Desfazer" brings a dictation of 5 s or more back. A cancel
  pressed right after "Tentar de novo" or "Desfazer" is no longer lost, and the retry no longer
  makes the tray wait for the keyring. When the indicator window cannot be built, the start,
  pasted and no-speech notices come back (holetz/eclume#637).
- A dictation cancelled while its template is being applied or right before the paste no longer
  leaves its text in the history or on the clipboard: the clipboard text from before comes back,
  so "Desfazer" adds one history entry, not two, and restores what you had copied. A cancel that
  lands after the paste key was sent is still reported as pasted ("Ditado colado"), not as
  cancelled (holetz/eclume#645).
- A cancelled dictation now leaves no trace at all: a full history keeps every entry (the oldest
  is no longer lost), the clipboard and the PRIMARY selection (middle-click) get their text from
  before back, or are emptied when they held no text (a copy made since is kept), and a cancel
  that lands right after the key release ends as cancelled with no stop sound, whatever the
  clip's length, keeping the clip for "Desfazer" (holetz/eclume#649, holetz/eclume#652).
- The updater retries a skipped or failed check after a few minutes (5 min, doubling up to 1 h)
  instead of waiting 6 h, and a download deferred while the app was busy is installed on the
  retry (holetz/eclume#595).
- An install from before 0.6.0 keeps its pairing, pinned CA, queue and recordings: on the first
  start the app moves the data of the old app identifier (`br.com.eloysekonell.eclume`) to the
  new one and fixes the paths stored inside (holetz/eclume#381).

## [0.9.2] - 2026-12-06

### Alterado

- Dictation is part of the eclume tray icon: while you dictate, the icon, the label beside it
  ("Ditado") and the menu's status line show it, and the menu has "Abrir a janela de ditado" and,
  during a dictation, "Cancelar o ditado". The GNOME Shell extension no longer draws its own
  microphone button in the top panel. Log out and in after installing the update, so GNOME loads
  the new extension (holetz/eclume#462).

## [0.9.1] - 2026-12-04

### Corrigido

- The dictation shortcuts (`Ctrl+Alt+1` to `Ctrl+Alt+0`) work on GNOME Wayland: the GNOME Shell
  extension the `.deb` installs now has the Shell let them through, where before they were grabbed
  but never fired. Log out and in after installing the update (holetz/eclume#455).

## [0.9.0] - 2026-12-03

### Adicionado

- A dictation that was pasted no longer stays on the clipboard: once the paste reaches the app in
  focus, the clipboard goes back to the text it held before (a copy you made in the meantime wins,
  and the dictation stays in the history). Settings → Dictation → "Restaurar a área de
  transferência" turns it off (holetz/eclume#452).
- Every pasted dictation raises a "Ditado colado" notice saying whether the clipboard was restored;
  Settings → Dictation → "Avisar quando o ditado ficar pronto" turns it off. The "Texto copiado"
  notice, when the text could only be copied, still always shows (holetz/eclume#452).

### Corrigido

- The dictation window history shows each dictation as readable text across the window, in the
  regular font, with its actions below, instead of huge bold letters squeezed one per line on the
  left (holetz/eclume#452).
- Settings → Dictation shows the chosen paste key and saves a new one again (holetz/eclume#452).

## [0.8.0] - 2026-12-03

### Adicionado

- Push-to-talk dictation: hold `Ctrl+Alt+1` and speak to paste the raw text into the app in focus,
  or `Ctrl+Alt+2` to `Ctrl+Alt+9` to rewrite it with the dictation template on that slot first
  (a failed rewrite pastes the raw text). `Ctrl+Alt+0` opens a small always-on-top window with the
  local history (copy, paste again, apply another template) and the templates. Settings → Dictation
  turns it off and changes the shortcuts, the paste key and the history size. On Wayland the app
  copies the text and tells you to paste it. Needs the dictation API of the server (holetz/eclume#434).
- GNOME Shell extension for dictation on GNOME 46 or newer in Wayland, installed by the `.deb`: it
  makes `Ctrl+Alt+1` to `Ctrl+Alt+9` true hold-to-talk (release stops and delivers, `Esc` cancels),
  pastes the text into the focused window with the virtual keyboard, shows the dictation state in
  the panel near the clock and opens the dictation window at the top right. Wayland loads it after
  one log-out and in (`gnome-extensions enable dictation@eclume.holetz.github.io` if the app could
  not); without it the shortcut still toggles and the text stays on the clipboard
  (holetz/eclume#435).

## [0.7.0] - 2026-12-02

### Adicionado

- A meeting recording that looks forgotten asks "Still recording?" — when the meeting ended, nobody
  has spoken for a while, or it passed a ceiling — in a notification, the tray and the window, with
  Keep recording and Stop now. With no answer in 2 minutes it stops, drops the silent end and marks
  where the meeting ended or the voice stopped. On by default (3 min after the meeting, 15 min
  without voice, 4 h); Settings → Meetings → "Stop forgotten recordings" turns it off or changes
  each threshold (holetz/eclume#400).
- When the meeting changes under a recording — back-to-back Teams meetings, or leaving one call and
  joining another — the app notices: automatic recordings split into one per meeting, a recording
  you started asks "Split the recording?" (Split / Keep), and a marker always goes where the meeting
  changed. "Split recording" is also in the window, the tray and a global shortcut (`Ctrl+Alt+S`,
  `⌘⇧D` on macOS); Settings → Meetings → "When the meeting changes" picks By origin, Split, Ask or
  Ignore (holetz/eclume#401).

### Security

- The recording queue's bundled SQLite moves to 3.54 (rusqlite 0.41), past CVE-2026-119375
  (RUSTSEC-2026-0459), and the `cookie` and `url` libraries to their fixed releases
  (RUSTSEC-2026-0594, RUSTSEC-2026-0592) (holetz/eclume#425).

## [0.6.0] - 2026-11-06

### Adicionado

- Error and notice text sent by the app's core (sign-in, recording, sync and the synced folder)
  follows the app language too, in English or Portuguese (Brazil) (holetz/eclume#363).
- The desktop app in English and Portuguese (Brazil): the window, the help view, the tray menu and
  the notifications follow the account language, then the system language, with English as the
  default; Settings → General has a language switcher (Automatic, English, Português (Brasil))
  that applies at once, with no restart (holetz/eclume#253).

### Alterado

- The app identifier is now `io.github.holetz.eclume` (holetz/eclume#247). The app keeps its data
  in new folders, so an existing install must copy `~/.config/br.com.eloysekonell.eclume` and
  `~/.local/share/br.com.eloysekonell.eclume` to the `io.github.holetz.eclume` names before the first
  start, or pair again.
- Dependencies raised to the releases that fix the RustSec advisories on rustls, tokio and the bundled
  root certificates (holetz/eclume#298).
- O `.md` da pasta sincronizada avisa quando o resumo é de uma versão anterior da transcrição: a
  propriedade `summary_stale: true` e um aviso no topo, com o mesmo texto do web (holetz/eclume#186).

## [0.5.2] - 2026-10-07

### Alterado

- Menos consultas ao servidor: desfechos, recentes e pasta sincronizada repartem uma leitura por
  minuto, as recentes recuam até 60 s quando o servidor falha e as pendentes da pasta são relidas
  uma a uma, sem listar a biblioteca inteira (holetz/eclume#153).

## [0.5.1] - 2026-10-05

### Adicionado

- As gravações recentes também no menu do ícone ao lado do relógio, com o estado de cada uma e
  um submenu para copiar o resumo, abrir no web ou tentar o envio de novo (holetz/eclume#147).
- Quantas gravações o menu do ícone mostra, em Configurações → Geral, à parte da janela: uma por
  padrão.

### Alterado

- Em Configurações → Geral, a opção da janela passa a se chamar "Gravações recentes na janela".

## [0.5.0] - 2026-10-05

### Adicionado

- Painel das gravações recentes no topo, com a etapa e o progresso de cada uma, o "Precisa de
  você" quando a gravação pede ação (inclusive quando espera os nomes dos locutores) e o botão
  para copiar o resumo (holetz/eclume#141, holetz/eclume#144).
- Quantas gravações o painel mostra, em Configurações → Geral.
- Aviso quando uma gravação fica aguardando a marcação dos locutores.

## [0.4.1] - 2026-10-01

### Adicionado

- O microfone se reconecta sozinho quando cai no meio da reunião.
- A gravação sempre fecha o arquivo e avisa quando para sem você pedir.
- Posição na fila de transcrição e estado do processador na bandeja.
- Aviso quando o resumo fica pronto ou falha.
- Idioma da transcrição escolhido por arquivo, além do padrão da conta.
- Build do instalador do Windows pronto para a assinatura de código.

### Mudado

- Estados do processamento com nome e motivo, iguais aos do web e do celular.
- Configurações reorganizadas, com as regras do processamento automático juntas.
- Cores e contraste dos controles no Design System.
- A CA do servidor fica fixada de forma estrita, e o app acompanha a rotação para a raiz própria
  com restrição de nome.

### Corrigido

- O app travava ao salvar as configurações (deadlock no refresh da bandeja).
- Congelamentos da janela: pânicos isolados em cada laço, parada da gravação fora do lock e
  comandos assíncronos.

## [0.4.0] - 2026-09-30

### Adicionado

- O app inicia com o sistema ao ser instalado, com a opção para desativar.

### Removido

- Funções sem uso e textos que citavam versões antigas.

## [0.3.0] - 2026-09-29

### Adicionado

- Pasta sincronizada: os resumos e as transcrições em Markdown numa pasta local, organizados por
  coleção e por mês, prontos para o Obsidian ou um agente.
- Gravação das chamadas do WhatsApp, com detecção e política próprias.
- Tema do sistema, claro ou escuro, e ícones da bandeja por estado.
- Idioma da transcrição nas configurações.
- Aviso de resumo pronto com "Copiar" e "Abrir".
- Teste por fonte na aba Áudio, com microfone e áudio do sistema que podem ficar em "Nenhum".

### Mudado

- Detector de silêncio relativo à fala, com histerese e voz sustentada.
- Importar abre direto o seletor de arquivos do sistema.
- O release passa a incluir o Windows por padrão.

### Corrigido

- O chaveiro roda numa thread própria e o updater não depende dele.
- Pânicos vão para o `eclume.log` com a thread, o local e o backtrace.

## [0.2.1] - 2026-09-27

### Corrigido

- A CA anunciada pelo mDNS só é aceita depois da conferência.
- Os marcadores ficam travados durante o upload.
- O login do dispositivo pede o aceite do aviso na web quando o servidor exige.

## [0.2.0] - 2026-09-27

### Adicionado

- O app no Design System: abas Reuniões, Armazenamento, Áudio e Servidor, menu da bandeja,
  notificações, menu de ajuda e atalhos de teclado.
- Login com e-mail e senha ou código e pareamento do dispositivo.
- Descoberta do servidor na rede e endereço embutido no instalador, com a CA fixada pela impressão
  digital.
- Upload com a natureza, a origem da data e os marcadores.
- Aviso de versão atualizada.

## [0.1.2] - 2026-09-25

### Corrigido

- A mixagem preserva a faixa que volta de um silêncio sem pacotes.
- A detecção reconhece o próprio app pelo executável, não pelo caminho.

### Adicionado

- Log do app em arquivo rotacionado.

## [0.1.1] - 2026-09-25

### Adicionado

- O updater confia na CA extra do sync.

## [0.1.0] - 2026-09-24

### Adicionado

- Primeira versão: captura do microfone e do áudio do sistema, bandeja, detecção de reuniões,
  sincronização com o servidor e instaladores para Windows e Linux com updater.
