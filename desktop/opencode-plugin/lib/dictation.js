// The plugin's pure logic, with no host service: what the binary is run with, how the clip is handed
// to it, how its answer reads, the capture's ceiling and floor, the toggle/cancel state machine, the
// pill's look and a timeout race. CommonJS with no Node API, so the same file loads in OpenCode
// Desktop's plugin runtime and under `node --test`.
// Contract: docs/standards/code/desktop-interface.md §The OpenCode plugin.

// Five minutes, 9.6 MB of 16 kHz mono 16-bit WAV: the server takes a little more, 305 s and 10 MiB.
// The host captures up to 600 s.
const MAX_SECONDS = 300
const SAMPLE_RATE = 16000
const CHANNELS = 1
const WAV_HEADER_BYTES = 44
const BYTES_PER_SECOND = SAMPLE_RATE * CHANNELS * 2
// Below this the server can only answer `empty_text`, after a full round trip.
const MIN_SECONDS = 0.3
// The host kills the binary at 400 s, above the binary's own HTTP timeout (390 s, which sends the clip
// over a slow link too) and the server's wait for the text, a model still loading included (300 s):
// the innermost limit is the one that knows what went wrong.
// `server/tests/test_dictation_limits.py` pins the order.
const TIMEOUT_SECONDS = 400
// The warm-up's own: the server answers it at once, and the binary gives it 10 s.
const WARM_UP_TIMEOUT_SECONDS = 15
// A loaded model answers in less than this; a longer wait gets the model load as its name.
const LOADED_ANSWER_SECONDS = 2
// The plugin's own limits, so a promise the host never settles cannot hold the pill: a capture
// stops in milliseconds, and the answer gets the host's timeout plus a margin.
const STOP_TIMEOUT_SECONDS = 5
const ANSWER_TIMEOUT_SECONDS = 405
// `Process.Spawn` only queues the binary: until the host has started it, `WriteBytes` returns false
// and drops the bytes, so the clip is offered again until the host takes it. It takes a whole clip at
// once and writes it from a thread of its own: the wait is for the start, whatever the clip's size.
const WRITE_RETRY_SECONDS = 0.05
const WRITE_TIMEOUT_SECONDS = 5
// An input level above this counts as sound; the pill shows it for `HEARD_SECONDS` after.
const SOUND_LEVEL = 0.01
const HEARD_SECONDS = 1
const FLAG = "--dictate-stdin"
const WARM_UP_FLAG = "--warm-up"

/** `Audio.StartCaptureAsync` options: the WAV the server accepts, capped at `MAX_SECONDS`. */
function captureOptions() {
  return { format: "wav", sampleRate: SAMPLE_RATE, channels: CHANNELS, maxSeconds: MAX_SECONDS }
}

/** `Process.Spawn` spec: the binary alone with its fixed flag, no shell, stdin kept for the clip. */
function spawnSpec(binary) {
  if (typeof binary !== "string" || binary.trim() === "") {
    throw new Error("the eclume binary is not configured")
  }
  return { program: binary, args: [FLAG], keepStdin: true, timeout: TIMEOUT_SECONDS }
}

/**
 * `Process.Spawn` spec for the warm-up, run when a recording starts. Stdin is not kept: a binary
 * from before the warm-up reads the first flag alone, finds no clip and exits without a request.
 */
function warmUpSpec(binary) {
  return { program: binary, args: [FLAG, WARM_UP_FLAG], timeout: WARM_UP_TIMEOUT_SECONDS }
}

/**
 * Whether the warm-up's answer (its last stdout line, `{"model": "<state>"}`) says the model is
 * loading. Everything else, an error, an older binary's answer or a state this plugin does not
 * know, is no news.
 */
function modelLoading(stdout) {
  try {
    return JSON.parse(String(stdout || "").trim().split(/\r?\n/).pop()).model === "loading"
  } catch (_err) {
    return false
  }
}

/** Whether a capture started at `startedAt` (ms) reached the ceiling at `now` (ms). */
function reachedLimit(startedAt, now) {
  return now - startedAt >= MAX_SECONDS * 1000
}

/** Seconds of audio in a 16 kHz mono 16-bit WAV, from its size. */
function clipSeconds(wav) {
  const bytes = wav && typeof wav.length === "number" ? wav.length : 0
  return Math.max(0, bytes - WAV_HEADER_BYTES) / BYTES_PER_SECOND
}

/** Whether a clip is too short to send. */
function tooShort(wav) {
  return clipSeconds(wav) < MIN_SECONDS
}

const MESSAGES = {
  not_signed_in: "Sign in to the eclume app to dictate.",
  no_server: "Choose a server in the eclume app to dictate.",
  ca_changed: "The eclume server's certificate changed: sign in to the eclume app again.",
  quota_exceeded: "The eclume account's transcription quota is used up.",
  audio_too_long: "The dictation is longer than the server accepts.",
  audio_too_large: "The dictation is longer than the server accepts.",
  payload_too_large: "The dictation is longer than the server accepts.",
  http_413: "The dictation is longer than the server accepts.",
  rate_limited: "Too many dictations in a minute: wait a moment and try again.",
  dictation_unavailable: "The eclume server cannot transcribe right now.",
  host_in_use: "The machine that transcribes is being used by a game: dictation returns a few minutes after it ends.",
  unreachable: "The eclume server could not be reached.",
  empty_audio: "Nothing was recorded.",
  empty_text: "No speech was recognised.",
  too_short: "Too short: speak a little longer.",
  stop_timeout: "The microphone did not stop in time.",
  binary_missing: "The eclume app was not found: install or reopen it.",
  clip_not_delivered: "OpenCode did not pass the recording to the eclume app: try again.",
  timeout: "The eclume server took too long to answer.",
  bad_answer: "The eclume app gave an answer the plugin cannot read.",
}

/** The message shown for an error code; an unknown code is named as it came. */
function messageFor(code) {
  return MESSAGES[code] || `Dictation failed (${code}).`
}

function failure(code) {
  return { ok: false, code, message: messageFor(code) }
}

/**
 * Reads the binary's answer: its last stdout line is the transcription JSON, or
 * `{"error": "<code>"}`. Returns `{ ok: true, text }` with the raw `text` (never `rewritten_text`;
 * a `rewrite_error` is ignored), or `{ ok: false, code, message }`. `exit` is `Process`'s
 * `ProcessExit`: a program that could not start or was timed out fails before its stdout is read.
 */
function parseAnswer(stdout, exit) {
  if (exit && exit.error) return failure("binary_missing")
  if (exit && exit.timedOut) return failure("timeout")
  const lines = String(stdout || "")
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line !== "")
  if (lines.length === 0) return failure("bad_answer")
  let answer
  try {
    answer = JSON.parse(lines[lines.length - 1])
  } catch (_err) {
    return failure("bad_answer")
  }
  if (!answer || typeof answer !== "object") return failure("bad_answer")
  if (typeof answer.error === "string" && answer.error !== "") return failure(answer.error)
  if (typeof answer.text !== "string") return failure("bad_answer")
  const text = answer.text.trim()
  if (text === "") return failure("empty_text")
  return { ok: true, text }
}

/**
 * The state machine. States: `idle`, `recording` and `transcribing`. Events: `toggle` (the keybind
 * or a click on the pill), `limit` (the ceiling), `startFailed` (no capture), `cancel` and `done`
 * (the dictation ended, however it ended). Returns the next state and the action the caller runs:
 * `start`, `stop`, `discard` (drop the capture), `abort` (kill the process; a late answer is
 * ignored) or `none`.
 */
function next(state, event) {
  const current = state || { name: "idle" }
  switch (current.name) {
    case "idle":
      if (event === "toggle") return { state: { name: "recording" }, action: "start" }
      return { state: current, action: "none" }
    case "recording":
      if (event === "toggle" || event === "limit") {
        return { state: { name: "transcribing" }, action: "stop" }
      }
      if (event === "startFailed") return { state: { name: "idle" }, action: "none" }
      if (event === "cancel") return { state: { name: "idle" }, action: "discard" }
      return { state: current, action: "none" }
    case "transcribing":
      if (event === "done") return { state: { name: "idle" }, action: "none" }
      // A keybind press here is a stray double press; only an explicit cancel drops the answer.
      if (event === "cancel") return { state: { name: "idle" }, action: "abort" }
      return { state: current, action: "none" }
    default:
      return { state: { name: "idle" }, action: "none" }
  }
}

/** `mm:ss` of a duration in ms, as `0:03` or `1:05`. */
function formatElapsed(ms) {
  const seconds = Math.max(0, Math.floor((ms || 0) / 1000))
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`
}

const KEY_NAMES = { mod: "Ctrl", ctrl: "Ctrl", control: "Ctrl", meta: "Cmd", cmd: "Cmd", alt: "Alt", shift: "Shift" }

/** A keybind as people read it: `mod+shift+e` → `Ctrl+Shift+E`; empty without one. */
function formatKeys(bind) {
  if (typeof bind !== "string" || bind.trim() === "") return ""
  return bind
    .trim()
    .split("+")
    .filter((part) => part !== "")
    .map((part) => {
      const lower = part.toLowerCase()
      if (KEY_NAMES[lower]) return KEY_NAMES[lower]
      return part.length === 1 ? part.toUpperCase() : part.charAt(0).toUpperCase() + part.slice(1)
    })
    .join("+")
}

/** Whether the last sound, at `lastSoundAt` (ms), is recent enough at `now` (ms) to show. */
function heardRecently(lastSoundAt, now) {
  return typeof lastSoundAt === "number" && lastSoundAt > 0 && now - lastSoundAt < HEARD_SECONDS * 1000
}

/**
 * The composer pill for a state: `{ label, icon, tone, title }`. `info` carries the recording's
 * `elapsedMs`, whether the mic `heard` sound lately and the toggle's `keys` as formatted, and
 * whether a sent clip waits for the model (`loadingModel`).
 */
function pillView(state, info) {
  const name = state ? state.name : "idle"
  const { elapsedMs = 0, heard = false, keys = "", loadingModel = false } = info || {}
  if (name === "recording") {
    const hint = keys ? `${keys} to stop` : "click to stop"
    return {
      label: `Dictating ${formatElapsed(elapsedMs)} · ${hint}`,
      icon: heard ? "waveform" : "dash",
      tone: heard ? "success" : "warning",
      title: heard ? "The mic hears you. Click to stop" : "No sound from the mic. Click to stop",
    }
  }
  if (name === "transcribing" && loadingModel) {
    return {
      label: "Loading the model…",
      icon: "pencil-line",
      title: "The first dictation after a pause can take a minute or two. Click to cancel",
    }
  }
  if (name === "transcribing") {
    return { label: "Transcribing…", icon: "pencil-line", title: "Click to cancel" }
  }
  return {
    label: "Dictate",
    icon: "microphone",
    title: keys ? `eclume dictation: click or ${keys} to dictate` : "eclume dictation: click to dictate",
  }
}

/**
 * Settles with `promise`, or with `fallback()` when `seconds` pass first. `delay(seconds, fn)`
 * schedules and returns a handle `cancel(handle)` takes (the host's `task.delay`/`task.cancel`).
 * A rejection settles as the rejection, and the timer is always cancelled.
 */
function race(promise, seconds, delay, cancel, fallback) {
  return new Promise((resolve, reject) => {
    let settled = false
    const timer = delay(seconds, () => {
      if (settled) return
      settled = true
      try {
        resolve(fallback())
      } catch (err) {
        reject(err)
      }
    })
    Promise.resolve(promise).then(
      (value) => {
        if (settled) return
        settled = true
        if (cancel) cancel(timer)
        resolve(value)
      },
      (err) => {
        if (settled) return
        settled = true
        if (cancel) cancel(timer)
        reject(err)
      },
    )
  })
}

/**
 * Hands the clip to the binary: `write()` at once, then every `WRITE_RETRY_SECONDS` until it returns
 * true, for `WRITE_TIMEOUT_SECONDS`. `isCurrent()` is asked before each try, and nothing is written
 * once it is false. `delay` is the scheduler `race` takes. Always resolves, with the tries made and
 * the `outcome`: `accepted`, `refused` (never taken), `failed` (`write` threw: from a timer, nobody
 * else would hear it) or `stopped` (no longer current).
 */
function deliver(write, isCurrent, delay) {
  const maxAttempts = 1 + Math.round(WRITE_TIMEOUT_SECONDS / WRITE_RETRY_SECONDS)
  return new Promise((resolve) => {
    const offer = (attempts) => {
      if (!isCurrent()) {
        resolve({ outcome: "stopped", attempts: attempts - 1 })
        return
      }
      let accepted
      try {
        accepted = write()
      } catch (_err) {
        resolve({ outcome: "failed", attempts })
        return
      }
      if (accepted) resolve({ outcome: "accepted", attempts })
      else if (attempts === maxAttempts) resolve({ outcome: "refused", attempts })
      else delay(WRITE_RETRY_SECONDS, () => offer(attempts + 1))
    }
    offer(1)
  })
}

module.exports = {
  MAX_SECONDS,
  MIN_SECONDS,
  SAMPLE_RATE,
  CHANNELS,
  TIMEOUT_SECONDS,
  WARM_UP_TIMEOUT_SECONDS,
  LOADED_ANSWER_SECONDS,
  STOP_TIMEOUT_SECONDS,
  ANSWER_TIMEOUT_SECONDS,
  WRITE_RETRY_SECONDS,
  WRITE_TIMEOUT_SECONDS,
  SOUND_LEVEL,
  FLAG,
  captureOptions,
  spawnSpec,
  warmUpSpec,
  modelLoading,
  reachedLimit,
  clipSeconds,
  tooShort,
  messageFor,
  failure,
  parseAnswer,
  next,
  formatElapsed,
  formatKeys,
  heardRecently,
  pillView,
  race,
  deliver,
}
