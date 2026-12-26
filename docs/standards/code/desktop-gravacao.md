---
type: standard
title: Recording in the desktop app
description: The desktop app records mic and system audio mixed into Ogg/Opus mono 16 kHz (24 kbps), and the voice note with the microphone only, stopped by silence; it registers each recording in a local SQLite queue (v6, with kind, date origin, source, markers, title, agenda type and language chosen on stop, and the server title) with states recording → pending → syncing → synced or failed, resumption, backoff and retention, and exposes the Uploader and MeetingDetector traits that sync and detection implement — this is the format, the lifecycle, the pause and audio time, the stall limit and what happens to lost audio, the silence detector, the markers, the forgotten-recording guard, splitting a recording at a meeting change and the extension points; the crates are shared with the mobile app.
resource: desktop/crates/recorder/**, desktop/crates/audio-capture/**, desktop/src-tauri/src/**
tags: [code, desktop, audio, opus, fila, sqlite, tauri]
timestamp: 2026-12-24
audience: both
authority: current
source: holetz/eclume#6, holetz/eclume#28, holetz/eclume#40, holetz/eclume#41, holetz/eclume#57, holetz/eclume#118, holetz/eclume#121, holetz/eclume#147, holetz/eclume#400, holetz/eclume#401, holetz/eclume#435, holetz/eclume#628, holetz/eclume#637, quenching:specs/821.md
maintainer: holetz
---

# Recording in the desktop app

The desktop app records meetings on the user's machine and keeps them until sync. Everything that
does not depend on a device lives in the `eclume-recorder` crate (`desktop/crates/recorder`),
testable with synthetic audio; the real capture lives in `eclume-audio-capture`
(`desktop/crates/audio-capture`).

## Sources

- Two sources per recording: the **mic** (`cpal`) and the **system audio** (loopback) —
  PipeWire on a sink's monitor, falling back to the Pulse monitor, on Linux; WASAPI loopback
  on an endpoint on Windows; Core Audio process tap on macOS (14.2+).
- **Chosen in Settings · Audio**, each source with "Nenhum" (None):

| Source | `config.json` | Values |
|---|---|---|
| Microphone | `mic` | `null` (system default), the device name, or `"none"` |
| System audio | `system_source` | `"follow"` (default: follow the output in use), the id of an output, or `"none"` |

  `list_input_devices()` lists the microphones and `MicSource::open_named` opens the chosen one;
  `list_output_devices()` lists the outputs (Linux: the sink name, with the description as label;
  Windows: the active endpoints; macOS: empty, the tap follows the output in use and ignores an id
  with a warning) and `SystemSource::open_target` opens the chosen one. A choice that disappeared
  falls back to the default, with a warning in the window (`fell_back`). The old `system_audio`
  boolean is still read (`false` becomes `"none"`) and is no longer written. Both sources set to
  None are refused ("Escolha ao menos uma fonte de áudio"); with the microphone set to None,
  "Nova nota" and the shortcut answer "A nota precisa de um microfone".
- **Test per source.** "Fale para testar" (microphone) and "Toque algo para testar" (system) open
  the source for up to 10 s for the meter only, without recording (`source_test`,
  `source_test_meter`); one test at a time, and starting another ends the current one. The button
  becomes "Parar" (`source_test_stop`), which closes the source at once, and is disabled with the
  source set to None. Changing the source or leaving settings also stops the test.
- Every source implements `AudioSource`: `sample_rate()` and `read(timeout)`, which returns mono
  `f32` samples at the native rate — `Some(vec![])` when the timeout expires with no samples,
  `None` when the source has ended. The rate can change mid-recording and is re-read on every
  read. Four methods with defaults complete the trait: `has_queued()` (another read, right now,
  gives what follows the last one), `state()` (`SourceState::Live` or `Reconnecting { since }`),
  `dropped_samples()` (drops due to a full ring) and `label()` (the name in the log); the `impl` for
  `Box<T>` forwards them. **A source that wraps another forwards `has_queued()` and
  `dropped_samples()`**: with the defaults, what the inner source holds apart is not read in the
  same turn, and its losses are invisible.
- **The microphone reconnects.** `MicSource` is a `Reconnecting` (`audio-capture/src/reconnect.rs`)
  over the `cpal` opener: when the ring closes (stream error, device unplugged, Bluetooth profile
  switching), the source releases the old ring on a separate thread and reopens, also on a
  separate thread, with a wait of 0.5 s doubling up to 5 s, never giving up while the recording
  exists. While reconnecting, `read` delivers **silence at the pace of the clock**, at the last
  rate: the track does not fall behind, and duration, markers and the two tracks stay aligned
  with the meeting. Each attempt resolves the choice again (the name, else the default with
  `fell_back`). A follower checks every 2 s which microphone should be in use (with "system
  default", the OS default; with a name, that one when it reappears) and requests the switch
  after two consecutive readings, the criterion of the Windows system audio's
  `EndpointFollower`. The `None` of `read` still means a real end.
- **The silence of an absence ends where the new device opens.** The thread that opens it stamps the
  instant, and the source gives what is still owed up to it, at the old rate, before the first sample
  of the new ring, however late the recording loop reads (a [stall](#stalls-and-lost-audio)
  included); `has_queued()` is `true` in between, as on a switch. The time the device took to open
  is part of the silence.
- **A switch loses nothing the old ring held.** The thread that opens the new device cuts the old
  ring as soon as it opens (what the old device delivers afterwards is neither kept nor lost), and
  the source reads the old ring to its end, gap included, at its own rate, before it reads the new
  one and releases the old. `has_queued()` is `true` in between, and the recording loop reads again
  in the same turn, so the track does not lag behind the other in the mix (what a wrapper forwards
  is in the `AudioSource` rule above).
- The recording loop copies each track's state and the drops into the `Progress`
  (`source_states()`, `dropped_samples()`) on every turn; what happens when the loop itself stalls is
  in [Stalls and lost audio](#stalls-and-lost-audio).
- **Microphone out:** the reaper (1 s) calls `AppState::watch_sources()`. A loss above 5 s (the
  Bluetooth profile switch takes 1 to 3 s) puts "gravando sem microfone: tentando reconectar" in
  the window, "sem microfone" in the tray line and the notification "Microfone perdido · gravando
  sem a sua voz, tentando reconectar"; the return clears the warning.
- Recording proceeds with whatever opens: a source that fails becomes a warning in the window
  ("gravando sem …"), and it is only an error when none opens.

## Stalls and lost audio

One thread reads the sources, mixes, encodes and writes to disk. On a machine starved of CPU, memory
or disk, any of those steps can hold it for seconds, and nobody empties the rings meanwhile (spec
821: ten stalls in one meeting, from 3.1 s to 13.5 s).

- **The limit is 60 s.** Each source's ring holds `HOLD_SECONDS` (60) of audio at its rate, counted
  as 48 kHz at least (`ring::capacity_for`): 11.5 MB per open source. A shorter stall loses nothing,
  in any track. A source that changes to a rate above 48 kHz after opening holds less (30 s at
  96 kHz). A stop asked during a stall still records what the rings held.
- **The capture callback** (`RingWriter`) never allocates, locks or logs. The ring's memory is touched
  when it opens, so the callback is never the first to use a page.
- **Past the limit, lost audio becomes silence of the same length, in its place.** The writer counts
  each dropped sample and where the gap opened (atomics); the read that reaches the gap returns the
  zeros. The duration, the markers and the two tracks stay aligned, whatever each track's rate.
- **What is reported is time, per loss.** `Progress::losses()` and `Closed::losses()` list
  `AudioLoss { at_ms, lost_ms }`, the longest among the tracks that lost audio in the same stall.
  Dropped samples of tracks at different rates do not add up to a duration. What is discarded during
  a pause is not a loss.
- **The person is told.** The reaper calls `AppState::watch_losses()`: a marker "audio lost: 12 s" at
  the position of the loss, which goes up with the upload; the window notice "Part of the recording was
  lost · the computer stalled and 12 s of audio became silence", which stays until the next recording;
  and the same text as a notification. A loss found only when the recording stops is marked before
  delivery and announced on the next tick. The mobile app has the ring, the silence and the log, not the
  notice.
- **Log.** "N ms of microphone (or system audio) lost: its ring was full" for each loss; "recording
  thread held for N s: read, mix, encode, disk", with the time of each step, for a stall of 1 s or
  more; and the total in ms in the "recording X closed" line.
- **Out of reach.** The app cannot count what the operating system never delivered. A system output
  that delivers nothing while idle and starts playing in the middle of a stall has that stretch placed
  up to the length of the stall early: the ring carries no clock.

## File format

| Item | Value |
|---|---|
| Container | Ogg, one logical stream, `OpusHead` and `OpusTags` on their own pages |
| Codec | Opus, `Application::Voip`, 24 kbps, 20 ms frames |
| Channels and rate | mono, 16 kHz (`input sample rate` = 16000 in the `OpusHead`) |
| Granule | at 48 kHz; the last page's is `pre-skip + amostras reais × 3` (real samples), so the duration is exact |
| Pages | one every ~1 s of audio, flushed to disk on close |

It is the same format the browser produces on upload
([formato-audio-upload.md](formato-audio-upload.md)); only the bitrate differs (24 kbps here,
with long meetings in mind). The mix resamples each source to 16 kHz (sinc, `rubato`), sums with
a hard limiter at ±1.0 and, if a source falls more than 200 ms behind the others, pads it with
silence — so a suspended sink monitor or an idle WASAPI loopback (which delivers no packet at
all while nothing plays) does not stall the recording. That silence becomes a debt of at most
200 ms, deducted **only from the surplus**: from the samples the source delivers ahead of the
longest queue among the others, the case of a delayed burst. The source that resumes delivering
in real time after a silence comes in aligned and whole; deducting the debt from every new sample
erased the system audio after the first pause (holetz/eclume#28).

## Voice note and silence stop

- `AppState::start_note()` opens **only the microphone**, through the same `capture.rs` and with
  the chosen device: a note is the speech of whoever records, and the system audio would bring in
  music and notifications. The queue row is born with `kind = 'note'`, and the upload carries
  `kind: note`.
- **Detector** (`recorder/src/vad.rs`, pure), over the mixed 16 kHz samples the `record_loop`
  already produces, in 20 ms frames (320 samples):

| Parameter | Value |
|---|---|
| Level | the frame's RMS in dBFS |
| Noise floor | the 20th percentile of the levels of the last 3 s (150 frames, only those before the frame); a fan switched on midway becomes the floor in about 1 s. Digital silence (below −90 dBFS) enters the window but never becomes the floor: when the percentile falls on it, only the absolute limits apply, so that the zeroed pauses of a noise suppressor do not drag the floor up to the speech itself |
| Voice | enters with `nível > max(piso + 12 dB, −55 dBFS)` and holds with `nível > max(piso + 8 dB, −58 dBFS)` (hysteresis) |
| Sustained voice | the current frame is voice, and at least 5 of the last 10, the current one included, are too (100 ms in 200 ms): only it resets the silence and counts as voice heard. A click, a key or a slamming door do not restart the count |
| Speech gate | after the first sustained voice, only a frame at most 25 dB below the recent speech peak resets the silence (the peak falls 2.5 dB/s). A breath, a distant "hum" or a chair stay out: in a real note, a breath 30 dB below the speech held the stop for 1.8 s longer |
| `Silence` | the silence, counted since the last frame of sustained voice, exceeded the configured value (2, 4 or 8 s; default 4 s), and only after there has been sustained voice. The window's countdown only appears after 300 ms without voice, so it does not flicker between syllables |
| `NoSpeech` | no voice in the first 10 s |
| Meter | the last 16 levels, from −60 to 0 dBFS mapped to 0 to 1 |

- With "Nunca" (Never; `note_silence_s: null`), the detector only feeds the meter. Energy with an
  adaptive floor is enough for "the person stopped talking" with a single speaker close to the
  microphone, with no native dependency and testable with synthetic audio; a trained VAD (WebRTC
  via FFI, Silero via `onnxruntime`) does not pay off.
- **Session.** `session::start` receives `StartOptions { kind, stop_after_silence }`. A shared
  `Progress` exposes `position_ms()` (recorded samples ÷ 16), `meter()`, `level()` and
  `stop_reason()`. The
  `record_loop` ends on its own on `Silence` or `NoSpeech`, and the reaper, which closes finished
  recordings every 1 s, decides by the reason: `SourcesEnded` gives the usual warning; `Silence`,
  the notification "Nota salva · 42 s · processando no servidor"; `NoSpeech` **discards** the note
  (`queue.discard` and the file deleted) with "Nota descartada · não ouvimos voz".
- **Manual stop** by the same shortcut, by the button ("Parar nota") or by the tray; a stop by
  hand is never discarded. With a recording in progress, "Nova nota" answers "Já há uma gravação
  em andamento", and the shortcut does not open another capture.
- The window shows the meter (`note_meter`, every 100 ms) and "Silêncio · para em N s". Nothing
  else opens (variant A): the tray switches the icon and shows the time — in the title, on macOS
  and Linux; in the tooltip, on Windows, whose notification area shows no text.

## Pause, audio time and level

- `ActiveRecording::set_paused(bool)` pauses without closing the sources: the loop keeps reading
  and mixing, and discards what it reads. Reopening the microphone in the background would run
  into the phone's restrictions (Android 14+), and the open device gives instant resumption.
- **Audio time** is the recorded time without the pauses: `audio_ms()` (the `Progress`'s
  `position_ms()`) is the markers' `at_ms` and becomes the upload's `duration_ms`. The screens'
  clock shows audio time.
- `level()` is the RMS of the last recorded stretch, from 0 to 1, and drops to 0 when paused: it
  is the continuous meter the UI reads every 100 ms (the note's `meter()` remains the detector's
  dBFS history).
- `RecorderConfig` carries, besides `dir` and `bitrate`, the `source` written to the queue
  (`desktop`, the default, or `mobile`) and `ask_details`: with it, `stop` leaves the row with
  `details_pending`.

## Markers

- `AppState::add_marker(note)` marks the active recording's `position_ms()` — the position in the
  **audio**, not the clock, so that a source gap does not misalign the marker — with a
  `client_id` UUID v4, in the queue's `markers` table. `set_marker_note` edits the note (up to 500
  characters) while the recording has not been uploaded.
- Entry points: the window's "Marcador" button (with the last marker's note), the tray's
  "Adicionar marcador" item (only while recording) and the global shortcut, which opens nothing
  and does not notify, so as not to disturb the meeting. The tray tooltip says "3 marcadores".
- **Automatic markers:** a microphone loss above 5 s marks "microfone perdido" at the instant of
  the drop (the position in the audio minus the time out), and the return marks "microfone de
  volta". Audio lost to a stall marks "audio lost: <duration>" where it was lost, in the app
  language ([Stalls and lost audio](#stalls-and-lost-audio)). On the phone, also "silenciado pelo sistema" ([mobile-app.md](mobile-app.md)). The
  [forgotten-recording guard](#forgotten-recording-guard) marks "meeting ended" and "no voice
  since here" (in the app language) where its condition began. A detected meeting change marks
  "possible meeting change: <title>" at the audio position of the change, and a meeting recording
  that starts with a known meeting title gets "Meeting: <title>" at 0 ms ([Split
  recording](#split-recording)).
- Markers go up **with the upload** (`UploadCreate.markers`), idempotent by `client_id`:
  resumption and the deduplicated upload resend the same ones, and the server merges them without
  duplicating (holetz/eclume#34).

## Forgotten-recording guard

A meeting recording that outlives its meeting fills the queue and the transcription with silence.
The guard (`eclume-detect`, `crates/detect/src/guard.rs`, pure with an injected clock) watches
every **meeting** recording, manual or automatic — never a voice note, which has its own silence
stop — and the reaper ticks it every 1 s with the audio time, the silence since the last sustained
voice and whether a meeting is detected now.

- **Voice in meetings.** The meeting `record_loop` also runs the [silence
  detector](#voice-note-and-silence-stop) without a stop (`SilenceDetector::new(None)`), and
  `Progress::silence_ms()` is the audio time since its last sustained voice (since the start
  without any). It never ends a meeting recording by itself.

| Condition | Holds when | Snoozed by "Keep recording" until |
|---|---|---|
| Meeting over | the recording saw a detected meeting and none has been detected for `meeting_over_minutes` (wall clock) | a meeting is detected again |
| No voice | `silence_ms ≥ silence_minutes` | voice is heard after the silence it covered |
| Too long | the audio time passed `max_hours` × (1 + keeps) | another `max_hours` |

- **One question at a time**, in that precedence. It goes out as a native notification ("Still
  recording?", the reason and "stops in 2 min", with Keep recording and Stop now), in the tray
  (the status line and two items) and on the window's home screen. The question is **withdrawn**
  when its condition clears (the meeting returns, someone speaks, the guard is turned off).
- **Unanswered for 2 minutes** (`ANSWER_WITHIN`), the recording stops and the "Recording stopped
  · {duration} saved · {reason}" notice goes out. Stop now stops at once and keeps the whole
  file.
- **Trim.** Only the unanswered stop drops the tail: the cut is the later of the condition's
  start and the last voice, never 0 (no voice since the start may be a detector miss) and none for
  too long. `Closed::trim_to(at_ms)` runs between close and delivery: `encode::truncate` copies
  the Ogg pages up to the first one whose granule passes the cut (page-granular, so up to about a
  second stays), ends the stream on it and writes `<id>.ogg.trim`, which is synced, re-read with
  `encode::duration_ms` and renamed over the recording. Any failure keeps the original whole and
  is only logged. `Queue::clamp_markers` then moves markers past the new end to it.
- **Markers.** On asking, "meeting ended" or "no voice since here" goes at the audio position
  where the condition began; too long marks nothing.
- **Config.** `config.json` → `guard: { enabled, meeting_over_minutes, silence_minutes,
  max_hours }`, on by default (also for a file from an earlier version) with 3 min, 15 min and
  4 h; `null` in a threshold means Never. `validate` accepts 1–120 min, 1–240 min and 1–24 h.
  The desktop app never pauses a meeting recording, so the guard ignores pause.

## Split recording

Back-to-back meetings in the same app hold the mic the whole time, so one recording would carry
both. `AppState::split_recording(open)` closes the current **meeting** recording and opens the next
one as a new queue row, with the same origin (manual stays manual, automatic keeps its app and
`capture.meeting_app`) and the sources opened again by `open`. It is close then open: no overlap,
and the gap is the time it takes to open the devices. A voice note, or a recording starting or
stopping, is `Busy`; with nothing recording it is an error.

- **Who splits.** The person, through "Dividir gravação" (Split recording): the window button
  beside the marker, the tray item (only while a meeting is recorded) and the global shortcut
  (`Ctrl+Alt+S`, `⌘⇧D` on macOS because `⌘⇧S` is Save As everywhere; `--split-recording` on the
  command line). And detection, by the `on_change` policy
  ([desktop-deteccao-e-sync.md](desktop-deteccao-e-sync.md#policies-and-automatic-recording)):
  automatic recordings split, manual ones ask "Dividir a gravação?" (Split / Keep) by default.
- **Markers.** Every detected change marks "possible meeting change: <title>" (without the title
  when none is known) in the meeting recording at `position_ms()` of the change, whatever the
  policy does, so the web can split there later. The next recording gets "Meeting: <title>" at
  0 ms when the meeting has a known title. Both are in the account's locale (`i18n.rs`).
- **The pending question** goes away when the meeting ends, at the next change, when the
  recording stops, or when the policy changes to split or ignore. A late "Split" after the
  recording stopped splits nothing.
- The forgotten-recording guard of the closed recording ends with it; the next one gets a fresh
  guard.

## Files and queue

- The data lives in the app's data directory (`app_data_dir`): `queue.sqlite` and `gravacoes/`.
- The recording is born as `gravacoes/<id>.ogg.part` and becomes `<id>.ogg` on stop.
- The queue is the `recordings` table (`id`, `path`, `started_at`, `ended_at`, `duration_ms`,
  `bytes`, `status`, `interrupted`, `attempts`, `last_error`, `remote_id`), with instants in Unix
  milliseconds. Schema v2 (`user_version = 2`) adds `upload_id` and `sha256` (upload resumption),
  `next_attempt_at` (backoff), `synced_at` (server confirmation), `purged_at` (local file deleted
  by retention) and `meeting_app` (the detected meeting's app, in the contract's vocabulary).
  Schema v3 (`user_version = 3`) adds `kind` (`meeting|note`, default `meeting`),
  `recorded_at_source` (`capture|file_metadata|user`, default `capture`), `source`
  (`desktop|upload`, default `desktop`), `original_name` and `content_type` (null is
  `audio/ogg; codecs=opus`), and the table `markers (client_id PRIMARY KEY, recording_id, at_ms,
  note, created_at)`. Schema v4 (`user_version = 4`) adds `title` and `agenda_type_id` (chosen on
  stop and carried in the `UploadCreate`), `details_pending` (0/1) and the `mobile` value in
  `source`. Schema v5 (`user_version = 5`, holetz/eclume#118) adds `server_title`, the title the
  server gave the recording, read from the listing by `?since=` (desktop) or in the network cycle
  and in the detail (phone); the queue shows the title given on stop, else this one. Schema v6
  (`user_version = 6`, holetz/eclume#121) adds `language`, the recording's transcription language
  (`auto` requests detection), which the upload sends ahead of the device language. A v1 to v5
  queue gains the columns on open, without losing rows.
- v3 methods: `set_kind`, `begin_import` (the import is born `pending`,
  [desktop-importacao.md](desktop-importacao.md)), `discard`, `add_marker`, `set_marker_note` and
  `markers(recording_id)`. From v4: `set_source`, `set_details_pending`, `save_details(id, título,
  tipo, idioma)` (empty values become null; releases the sync; only before the upload; the
  language since v6) and `release_details_pending`. From
  v5: `set_server_title(remote_id, título)`, which returns whether any row changed.

```
recording ──stop──▶ pending ──claim_next──▶ syncing ──▶ synced ──retention──▶ (purged_at)
    │                   ▲                        │
    ├─crash / stuck .part: recover_orphans ──┘   └──▶ failed ──retry_due / retry_failed──▶ pending
    │    (on open or a sweep every minute; interrupted = 1)
    └─recording failure or panic: stop closes anyway (interrupted = 1)
```

- **A stop that always closes:** `ActiveRecording::stop` keeps the recording thread's error or
  panic in the log instead of aborting; the reason becomes `StopReason::Failed` (a panic with no
  reason too). The `.part` is renamed with up to 5 attempts (200 ms doubling, ~3 s: antivirus and
  the Windows indexer hold the file for moments) and the row becomes `pending` with the duration
  from `Progress::position_ms` and, when the recording failed, `interrupted = 1`
  (`Queue::mark_interrupted`). `stop` only returns an error when the queue fails or the `.part`
  stays stuck; then the row stays in `recording` for the sweep.
- **Recovery:** `session::recover_orphans(fila, vivas)` settles each row in `recording` whose id
  is not in `vivas`: it renames the `.part` (the Ogg is readable up to the last written page) and
  moves it to `pending` with `interrupted = 1`, one row at a time: a refused `rename` leaves that
  row as it is, in the log, and moves on. On open, the app calls `session::recover` (orphans with
  no live ones, plus whatever stayed in `syncing` back to `pending`, and every `details_pending`
  dropped: the sheet that held the sync no longer exists); opening never fails because of a stuck
  `.part`. With the app open, the reaper calls `AppState::sweep_orphans` every minute, with the
  active recording's id read and held under the state lock (order state → queue), and no
  recording starts in the middle of the sweep.
  **Rule:** the sweep only touches a `recording` row whose id belongs to no live session of the
  process; a session being stopped also counts as live.
- `claim_next` reserves only `pending`, and skips the one with `details_pending` until
  `DETAILS_WAIT_MS` (10 min) after the end: a sheet left open and forgotten does not hold the sync
  forever. `mark_failed` schedules `next_attempt_at` by
  `retry_backoff_ms` (30 s doubling on each attempt, up to 1 h); `retry_due(agora, max)` returns
  to the queue the failures whose time has come, and `retry_failed(max)` returns them at once.
- `purge_candidates(até)` lists the `synced` ones with a `remote_id` whose file still exists;
  `mark_purged` records the removal. Nothing the server has not confirmed leaves the disk.

## Extension points

Implemented by `holetz/eclume#13`; the detail is in
[desktop-deteccao-e-sync.md](desktop-deteccao-e-sync.md).

- `Uploader::upload(&QueuedRecording) -> Result<String>` sends the file and returns the remote id;
  `sync_pending(&Mutex<Queue>, &dyn Uploader)` goes through every `pending`, isolates each failure
  in its own row and does not hold the queue during the upload. The implementation is the
  `eclume-sync` crate's `HttpUploader`, which keeps the upload in progress in the shared queue
  (`AppState::shared_queue()`).
- `MeetingDetector::poll() -> Option<MeetingEvent>` (`Started { app, title }` /
  `Changed { app, title }` / `Ended`, the title being the meeting's identity when the OS shows
  one), polled every second; the implementation is the `eclume-detect` crate's `DebouncedDetector`. The recording it
  starts uses `AppState::start_recording_as` with the origin (manual or detection, and the app),
  and the manual one still goes through `start_recording`.
- `AppState::set_syncing(bool)` turns on the "Sincronizando" (Syncing) state the tray shows.

## Dictation

- **Capture.** A dictation opens its own microphone stream (`MicSource::open_named`), so it
  coexists with a meeting recording; if the device refuses, a notice says so and the meeting is
  untouched. The clip is WAV 16 kHz mono 16-bit, capped at 300 s, 9.6 MB (the server takes 305 s and
  10 MiB, [dictation.md](../api/dictation.md#the-clip-and-the-ceilings-it-crosses)); a clip with no
  usable audio is discarded silently.
- **The end of the clip.** After the stop there is one more read, and further ones while
  `has_queued()` says the source keeps what follows apart (a microphone that changed or came back), so
  the clip ends with the new device's audio. At most 8 of those further reads, so a source that always
  says so cannot hold the dictation; the 300 s cap applies to them too, and a cancel still discards.
- **Delivery.** The text is transcribed and copied as it came (CLIPBOARD, and PRIMARY on X11), then the
  paste key is sent. Paste keys:
  `shift-insert` (default), `ctrl-v`, `ctrl-shift-v`, `none` (the config ids and the Settings
  values are the same kebab-case strings); macOS always sends Cmd+V.
- **Restore.** With `restore_clipboard` on (the default), the CLIPBOARD text is read before the
  first copy and, once the paste key was really sent, put back 800 ms later — only while the
  clipboard still holds the delivered text, so a copy the person made in between wins. Nothing is
  restored when the key was not sent (the text must wait there), when the clipboard held no text
  before (an image or files are not restored), or for PRIMARY. The dictation stays in the history.
- **Pasted, never typed.** The text always travels through the clipboard: it is the only path that
  carries any Unicode text on every platform. Typing it key by key was measured on GNOME Shell
  50.1 (a test extension calling `notify_keyval` with `Clutter.unicode_to_keysym`): Mutter's
  virtual keyboard drops every character outside the active keymap — "Ação" arrives as "Ao" on
  `us` and `us+alt-intl` and as "Aço" on `br` — and the dead-key characters (tilde, circumflex,
  grave accent) come out scrambled; the RemoteDesktop portal goes through the same Mutter path.
- **Notices.** Every delivered dictation raises one notice: "Texto copiado — cole com …" when the
  key was not sent (always shown: the person still has to paste), or "Ditado colado" when it was,
  saying whether the clipboard was restored or also holds the text (shown when `notify_ready` is
  on, the default). While the dictation indicator is shown
  ([desktop-interface.md](desktop-interface.md#dictation-shortcuts)), it replaces the start,
  toggle hint, busy, pasted and no-speech notices; "Texto copiado" and a failure
  still go to the notification centre, because they leave something for the person to do. Where the indicator is unavailable, switched off or its window
  cannot be built, every notice stays as above.
- **Injection** uses `enigo` on X11, Windows and macOS. On GNOME Wayland the app asks the Shell
  extension to type the key (`Paste` on its session bus name, see
  [desktop-interface.md](desktop-interface.md#gnome-shell-extension)), and the extension also
  drives press and release through `--dictate-start` and `--dictate-stop`, so the hold works. On
  Wayland without the extension the app cannot send keys, so it leaves the text on the clipboard
  and shows "Texto copiado — cole com …".
- **Progress.** The session reports where a dictation is, so a surface can answer "what is
  happening" without guessing. `dictation-changed` carries the `Status`: `phase` (`idle`,
  `recording`, `working`), `stage` (`opening` while the microphone is being opened, `listening`
  from the first audio, then `transcribing`, `loading_model`, `pasting`; none while idle),
  `listening_since_ms` (Unix milliseconds of the first audio, so elapsed time is now minus it) and
  `max_ms` (the 300 s cap, so the time left is `max_ms` minus the elapsed). Stage and level are measured, never inferred: the
  capture thread computes the level from the samples it already reads (RMS from -60..0 dBFS
  mapped to 0..1, read every 50 ms), and no second stream is opened.
- **Warm-up.** Starting a capture, or a retry, sends `POST /dictation/warm-up` from a thread of its own
  (`Client::for_warm_up`, 10 s), so the server loads the model while the person speaks
  ([dictation.md](../api/dictation.md#the-model-that-is-not-loaded)). The dictation neither waits for
  it nor fails with it. When it answered that the model was loading and the text has not come 2 s after
  the clip was sent, the stage goes from `transcribing` to `loading_model` and both windows read
  "Carregando o modelo…". The answer lives in the session (`Inner::model_loading`), so a late one never
  touches the next dictation.
- **Events and privacy.** `dictation-level` is a number from 0 to 1 and nothing else, sent at most
  30 times a second with `emit_to` only to the dictation windows (`dictation` and
  `dictation-indicator`), never broadcast: unthrottled events grew WebKit memory in Handy #1279.
  `dictation-outcome` says how the dictation ended — `kind` (`pasted`, `copied`, `no_speech`,
  `failed`, `cancelled`), `max_duration`, the paste key label (when the text
  only waits on the clipboard) and the error message — and is emitted right before the final
  `dictation-changed` to idle. **Neither event carries dictated text or audio**; the text stays in
  the clipboard and the local history.
- **Retry** (spec 628). The session keeps, **in memory only**, the last usable clip that was not
  delivered — one whose dictation failed (the server was unavailable, the 300 s timeout, the rate
  limit, a network drop) or that the person cancelled while recording or working
  (`eclume_dictation::kept::Keeper`, held by the session). It is never written to disk and the server stores nothing. It is dropped when a dictation
  is delivered (or finds no speech), when a new dictation starts recording, when dictation is turned
  off in the settings, 10 minutes after it was kept (an expiry timer, plus a check on every read) and
  when the app quits. A retry (`dictation::retry`) sends the same clip through the same `deliver` →
  `flow::run`: same history and paste rules, and a retry that fails keeps the
  clip again. Another dictation in progress gets the busy answer, and no clip kept gets a "No
  dictation to retry" notice. The caller's thread (a tray click, the command) only takes the kept
  clip and moves the session to Working; the status and the keyring read run
  on the retry's own thread. A dictation cancelled while pasting keeps its clip like
  one cancelled while transcribing (spec 637): `flow::run` ends it as `eclume_dictation::flow::Cancelled`
  when the cancel held the paste key back, never as text waiting on the clipboard; a paste key already sent stays a delivery, because the text
  is in the app. Such a cancel leaves what one while transcribing leaves (specs 645 and 649): the
  history, CLIPBOARD and PRIMARY exactly as before the run, and the clip kept for "Desfazer".
  `flow::run` takes the history entry back with `History::undo_push`, which also puts back the
  oldest entry a full history dropped to make room (`History::push_evicting`), so no entry of a
  full history is ever lost to a cancel. It puts the CLIPBOARD text from before back at once
  (`Delivery::restore_cancelled`) and, on Linux, the PRIMARY text from before
  (`Delivery::restore_primary_cancelled`, read with CLIPBOARD before the first write), each only
  while it still holds the text the dictation copied, so a middle-click never pastes the
  cancelled text and the retry reads what the person had copied. When a selection held no text
  before (empty, an image, files), the text from before is `None` and the cancel
  clears that selection instead, under the same guard (spec 652): an empty selection ends empty,
  non-text content was already overwritten by the dictation, and a copy or selection made since
  is kept. A late cancel, one that lands after the capture returned, also ends as `Cancelled`:
  `capture` turns the clip into `Ended::Cancelled` when its
  control was cancelled (`Clip::honoring_cancel`), so `finish` plays no stop cue, whatever the
  clip's length, and keeps the clip like any cancelled capture. A delivery is reported as `pasted` or `copied` whatever the cancel flag
  says, with its notice, never as `cancelled`. A cancel right after a retry is never lost: the retry clears the cancel under the
  same lock that moves the session to Working, and the move to Working clears it only when it
  leaves Recording. A cancel that lands between the end of the capture and the move to Working stands too: `request_cancel` signals the capture's control under the session lock, and the move to Working, when leaving Recording, reads that control under the same lock and keeps the cancel, so the dictation ends as cancelled with its clip kept for "Desfazer" instead of being pasted. The `dictation-outcome` event carries a boolean `retry`, true when a clip was
  kept and — for a cancel — lasted 5 s or more, never the clip. It is offered by the
  indicator ("Tentar de novo" on a failure, "Desfazer" for about 5 s on such a cancel), by the tray
  (while a clip is kept and nothing is in progress: "Tentar o último ditado de novo") and by
  `eclume-desktop --dictate-retry` ([desktop-interface.md](desktop-interface.md#dictation-shortcuts)).
- **Sound cues** (spec 629). Three short sound cues, synthesised in code (`eclume_dictation::cue`, no audio
  assets, each under 150 ms with a zero-ended envelope) and played on the default output device
  through `cpal` (`eclume_audio_capture::play_mono`) on a thread of their own, so the capture never
  waits for the output: the **start**, rising, when the first audio chunk arrives (the same moment as
  the `listening` stage, never at the key press); the **stop**, falling, on a release, a toggle stop
  or the cap; the **error**, low and double, on a failure (the microphone, the server) or no speech.
  A cancel plays nothing. The microphone hears the start cue, so the clip samples captured from the
  listening start for the cue's length plus 50 ms are zeroed before the clip is sent or kept
  (`cue::mute_window`); the stop and error cues play after the capture, so they mute nothing. No cue
  plays while a meeting or voice note is being recorded (the app captures system audio then and the
  cue would enter the recording; `AppState::is_recording`), nor with `dictation.sounds` off. A
  device that cannot play is logged and never blocks a dictation. The peak is the volume's gain:
  `low` 0.12 (the default), `medium` 0.3, `high` 0.6.
- **History** is a local file in the app data folder, newest first, trimmed to `history_size`
  (20 by default, 1 to 100); the window can clear it. An entry of 0.13 and before may carry the text a template
  made (`rewritten`): the window still shows, copies and pastes that one. The server stores neither audio nor text.
- The code is the `eclume-dictation` crate (WAV, clip, paste key, history, flow) plus
  `src-tauri/src/dictation.rs` (session, clipboard, injection, window and commands); the server
  contract is [dictation.md](../api/dictation.md).

## App and tray

- The window is born hidden and closing it only hides it; the app lives in the tray
  (AppIndicator on Linux, menu bar on macOS, notification area on Windows). On Linux the click
  only opens the menu, so every action lives in it, like the DS "Tray menu" frame: the status
  line, "Iniciar gravação" or "Parar gravação", "Nova nota", "Adicionar marcador" (only while
  recording), "Dividir gravação" (only while recording a meeting), "Importar arquivo…", "Abrir o eclume", "Abrir a biblioteca na web" and "Sair" (which
  closes the recording in progress first), with the shortcuts as accelerators. The meeting
  question comes in as two items, and so does the split question (Dividir, Manter). The window's UI is in
  [desktop-interface.md](desktop-interface.md).
- **Recent items in the menu** (holetz/eclume#147): between "Importar arquivo…" and "Abrir o
  eclume", so as not to move "Iniciar gravação", the Recentes section with the last
  `tray_recent_count` recordings (1 by default; 0 hides it): the disabled header ("Recentes", or
  "Recentes · N precisam de você"), "Nenhuma gravação recente" when empty, and one "Título ·
  Estado" line per recording ([desktop-deteccao-e-sync.md](desktop-deteccao-e-sync.md) §Recent
  recordings panel). A line with an action is a **submenu** with "Copiar resumo", "Abrir no web"
  and "Tentar agora", depending on the phase; with no action, an item that opens the window. The
  ids carry what the action uses (`recent-copy:<id
  remoto>`, `recent-open:<id remoto>`, `recent-retry:<id local>`, `recent-show:<chave>`). Copy
  reads the API on a thread and reports through a notification ("Resumo copiado" or the failure),
  the only feedback the tray has; Try now calls `sync_now` on a thread.
- **Dictation in the tray** (specs 462 and 902): with dictation on, "Abrir a janela de ditado"
  follows "Importar arquivo…", and "Cancelar o ditado" joins it
  while a dictation records or is being worked on. During a dictation the status line carries
  "Ditando…", "Transcrevendo…" or "Carregando o modelo…" right after the app's state. While the
  microphone listens, the icon shows its level and the label beside it the elapsed time ("0:42"), then
  the time left in the last 15 s; before that the label says "Ditado" with the recording icon, and
  while the server works it says what it waits for, with the syncing icon. After 3 s with every level under 0.05, the
  indicator's rule, the icon has no lit bar and the status line says "Nada ouvido: confira o microfone".
  Windows has no label beside an icon, so there the time is in the tooltip. A meeting or voice
  note being recorded keeps its own icon and label. The tray is the dictation state on every system; where the system allows it,
  the dictation indicator window near the clock also shows it live (`indicator.rs`,
  [desktop-interface.md](desktop-interface.md#dictation-shortcuts)).
- **The live tray has a light path of its own.** `tray::Meter` turns the readings the capture thread
  already takes into at most one change each 250 ms, and only when the step or the shown second
  changed; a step (four, from the loudest reading of the window) changes only 0.04 past its edge, so a
  level on an edge does not alternate. `tray::tick` then draws on the main thread over the state
  `apply` last read: the icon, the label and the tooltip, each only when it changes, and never the
  menu, which closes when rebuilt. Every other change of the session, silence included, calls
  `tray::refresh`. An icon change writes a PNG on Linux, to `$XDG_RUNTIME_DIR/tray-icon`, which is
  memory: that is why a dictation, 300 s at most, may follow the level and a meeting may not
  ([desktop-distribuicao.md](desktop-distribuicao.md)).
- **The menu is only rebuilt when it changes.** `tray::apply` builds the section on every update
  and only calls `set_menu` when the question, the recording, the shortcuts, the Recentes
  section or whether a dictation is in progress changed; progress does not enter the section, so transcription progress does not
  rebuild the menu.
- **Limits of the native menu.** Linux (libappindicator, through DBusMenu): clicking the icon only
  opens the menu; an item has no icon or tooltip; the text is plain, with no bold or color; each
  `set_menu` re-exports the whole menu and closes the open menu, which is why nothing that changes
  on every read goes into it; submenus work. Windows (Win32 popup menu): the menu is built on
  open, so replacing it is cheap; submenus work; there is no label beside the icon. On both, `&`
  is a mnemonic (the title escapes it as `&&`; the `_` changes it, escaping in GTK) and state
  always goes as text.
- The eclume web address comes from `config.json` in the app's config directory (`web_url`: the
  server the person signed in to, [desktop-deteccao-e-sync.md](desktop-deteccao-e-sync.md)) and
  can be overridden by `ECLUME_WEB_URL`.
- Opening devices can take seconds: start/stop runs off the UI thread.
- **Stop outside the lock:** `AppState::stop_recording` takes `active` under the state and keeps
  the id in `stopping`; with no lock at all, `ActiveRecording::close` (signal, join of the
  recording thread, driver teardown, `fsync`, `rename`); with the queue, `Closed::deliver`; under
  the state, clears `stopping`. While `stopping` exists, the visible state stays "Gravando"
  (Recording), starting or stopping again is `Busy` and the orphan sweep counts the id as live.
  "Sair" (Quit) closes the recording on a thread and calls `app.exit(0)` at the end. No join of a
  capture thread waits without a deadline: `join_with_deadline` (`eclume-audio-capture`, 3 s)
  releases the stuck thread with a warning in the log.
- **Panic-isolated loops:** the reaper, the sync, the synced folder, the detection and the note
  clock run each pass through `supervise::pass` (`catch_unwind`); a panic stays in the log (with
  the hook's backtrace) and the loop waits 1 s doubling up to 60 s, reset on success. The updater
  runs each check in a subtask and handles the panic `JoinError` the same way. A poisoned mutex
  does not make the app unusable: the state and the queue carry on through `into_inner`, with the
  poisoning in the log.
- **"In progress" flag only through a guard:** `syncing`, `mirror.running` and `importing` turn
  off in the `Drop` of a guard (`AppState::syncing`, `mirror_running`, `import_guard`), which takes
  the state even when poisoned: "Sincronizando" and "Já há uma importação em andamento" do not stay
  stuck after a panic.
- **`#[tauri::command(async)]` commands:** a synchronous command only reads or writes memory and
  the SQLite queue. Keyring, external process (`gsettings`), autostart registration, files outside
  the queue and network go in `#[tauri::command(async)]` (today `settings`, `save_settings`,
  `sign_out`, `storage_info`, `confirm_server`, `open_data_dir`, `open_log_dir`, plus the network
  ones). Opening Settings does not query the keyring: what the last read of the credential
  said is cached in the state, updated by the loops and on sign-in, sign-out and save. An `async`
  command never calls a Tauri API that dispatches to the main thread (shortcuts, tray, window) with
  the state or the queue held.
- When the recording stops on its own because the sources dropped or because the recording
  failed, the reaper (every second) closes the row and an OS notification goes out: "A gravação
  parou" with "<tempo>
  salvos · as fontes de áudio caíram" or "<tempo> salvos · falha ao gravar"; the window shows the
  same warning.
- `config.json` is written through a neighboring temporary file (`.config.json.tmp`) with
  `sync_all` and a rename; on failure, the temporary file is deleted. Opening only writes it when
  the opened version changes `last_version`. An unreadable file is renamed to
  `config.json.ilegivel-<ms>` before the default applies, and the window warns "A configuração
  estava ilegível e voltou ao padrão; a cópia está em …".
- The tray (menu, icon, title and tooltip) is only touched on the main thread. The Tauri setters
  (`set_text`, `set_menu`, `set_icon`, `set_title`, `set_tooltip`) dispatch to it and block until
  the reply: a background thread calling them while holding a lock the main thread also uses would
  freeze the app (#83). Background code requests the update through `tray::refresh` or
  `refresh_ui`, which runs at once on the main thread and, from another thread, only enqueues;
  whoever runs reads the state of the moment.
- The log (`info`, or the `RUST_LOG` filter) goes to stderr and to `eclume.log` in the app's log
  directory (`app_log_dir`: `%LOCALAPPDATA%\io.github.holetz.eclume\logs` on Windows,
  `~/.local/share/io.github.holetz.eclume/logs` on Linux, `~/Library/Logs/io.github.holetz.eclume`
  on macOS). Above 5 MB, the file becomes `eclume.log.1`, on open and also with the app open
  (the `Tee` counts the bytes and rotates under the `env_logger` lock). On Windows the release
  has no console, so the file is the only record of capture, sync and update failures.
  The first line of each open carries the version and the OS. A panic goes to the same log (its
  own hook) with the thread, the location and the backtrace: the default hook only writes to
  stderr, which an app opened from the system menu does not keep anywhere the person can find.
