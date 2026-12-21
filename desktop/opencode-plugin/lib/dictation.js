// The plugin's pure logic, with no host service: what the binary is run with, how its answer reads,
// the capture's ceiling and the toggle/hold state machine. CommonJS with no Node API, so the same
// file loads in OpenCode Desktop's plugin runtime and under `node --test`.
// Contract: docs/standards/code/desktop-interface.md §The OpenCode plugin.

// The server's dictation ceiling is a 4 MiB body: 120 s of 16 kHz mono 16-bit WAV is 3.84 MB.
const MAX_SECONDS = 120
const SAMPLE_RATE = 16000
const CHANNELS = 1
// The binary's own call to the server times out at 60 s; the host kills it 10 s after that.
const TIMEOUT_SECONDS = 70
const FLAG = "--dictate-stdin"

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

/** Whether a capture started at `startedAt` (ms) reached the ceiling at `now` (ms). */
function reachedLimit(startedAt, now) {
  return now - startedAt >= MAX_SECONDS * 1000
}

const MESSAGES = {
  not_signed_in: "Sign in to the eclume app to dictate.",
  no_server: "Choose a server in the eclume app to dictate.",
  ca_changed: "The eclume server's certificate changed: sign in to the eclume app again.",
  quota_exceeded: "The eclume account's transcription quota is used up.",
  audio_too_long: "The dictation is longer than the server accepts.",
  audio_too_large: "The dictation is longer than the server accepts.",
  rate_limited: "Too many dictations in a minute: wait a moment and try again.",
  dictation_unavailable: "The eclume server cannot transcribe right now.",
  unreachable: "The eclume server could not be reached.",
  empty_audio: "Nothing was recorded.",
  empty_text: "No speech was recognised.",
  binary_missing: "The eclume app was not found: install or reopen it.",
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
 * The toggle/hold state machine. States: `idle`, `recording` (with `mode` `toggle` or `hold`) and
 * `transcribing`. Events: `toggle` (the keybind), `holdStart`/`holdEnd` (the pill's hold area),
 * `limit` (the ceiling), `startFailed` (no capture) and `done` (the answer arrived). Returns the
 * next state and the action the caller runs: `start`, `stop` or `none`.
 */
function next(state, event) {
  const current = state || { name: "idle" }
  switch (current.name) {
    case "idle":
      if (event === "toggle") return { state: { name: "recording", mode: "toggle" }, action: "start" }
      if (event === "holdStart") return { state: { name: "recording", mode: "hold" }, action: "start" }
      return { state: current, action: "none" }
    case "recording":
      if (event === "startFailed") return { state: { name: "idle" }, action: "none" }
      if (event === "toggle" || event === "limit") {
        return { state: { name: "transcribing" }, action: "stop" }
      }
      // A release ends only a hold; a toggle keeps recording until the key is pressed again.
      if (event === "holdEnd" && current.mode === "hold") {
        return { state: { name: "transcribing" }, action: "stop" }
      }
      return { state: current, action: "none" }
    case "transcribing":
      if (event === "done") return { state: { name: "idle" }, action: "none" }
      return { state: current, action: "none" }
    default:
      return { state: { name: "idle" }, action: "none" }
  }
}

/** The pill's text for a state and the last input level (`0..1`). */
function pillLabel(state, level) {
  const name = state ? state.name : "idle"
  if (name === "recording") {
    const percent = Math.max(0, Math.min(100, Math.round((level || 0) * 100)))
    return `Listening ${percent}%`
  }
  if (name === "transcribing") return "Transcribing…"
  return "Dictate"
}

module.exports = {
  MAX_SECONDS,
  SAMPLE_RATE,
  CHANNELS,
  TIMEOUT_SECONDS,
  FLAG,
  captureOptions,
  spawnSpec,
  reachedLimit,
  messageFor,
  parseAnswer,
  next,
  pillLabel,
}
