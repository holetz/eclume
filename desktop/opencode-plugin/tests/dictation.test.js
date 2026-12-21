// The plugin's pure logic: `node --test desktop/opencode-plugin/tests/` (the desktop pillar).
const test = require("node:test")
const assert = require("node:assert/strict")

const dictation = require("../lib/dictation.js")

test("the binary runs alone with its fixed flag and stdin kept for the clip", () => {
  assert.deepEqual(dictation.spawnSpec("/opt/eclume/eclume"), {
    program: "/opt/eclume/eclume",
    args: ["--dictate-stdin"],
    keepStdin: true,
    timeout: 70,
  })
  assert.throws(() => dictation.spawnSpec(""))
  assert.throws(() => dictation.spawnSpec(undefined))
})

test("the capture is the WAV the server accepts, capped at 120 s", () => {
  assert.deepEqual(dictation.captureOptions(), {
    format: "wav",
    sampleRate: 16000,
    channels: 1,
    maxSeconds: 120,
  })
  // 120 s of 16 kHz mono 16-bit WAV fits under the server's 4 MiB ceiling.
  const bytes = 44 + dictation.MAX_SECONDS * dictation.SAMPLE_RATE * dictation.CHANNELS * 2
  assert.ok(bytes <= 4 * 1024 * 1024)
  assert.equal(dictation.reachedLimit(0, 119_999), false)
  assert.equal(dictation.reachedLimit(0, 120_000), true)
})

test("a transcription answer gives the raw text", () => {
  const stdout =
    '{"text":"  refactor the parser  ","language":"en","duration_ms":2100,"processing_ms":400,' +
    '"template_id":null,"rewritten_text":null,"rewrite_error":null}\n'
  assert.deepEqual(dictation.parseAnswer(stdout, { code: 0, timedOut: false, killed: false }), {
    ok: true,
    text: "refactor the parser",
  })
})

test("the rewrite is ignored: the raw text is inserted even with a rewrite_error", () => {
  const stdout = JSON.stringify({
    text: "raw words",
    rewritten_text: "Polished words.",
    rewrite_error: "rewrite_failed",
  })
  assert.deepEqual(dictation.parseAnswer(stdout, { code: 0 }), { ok: true, text: "raw words" })
})

test("an error answer gives its code and a message", () => {
  const signedOut = dictation.parseAnswer('{"error":"not_signed_in"}\n', { code: 1 })
  assert.equal(signedOut.ok, false)
  assert.equal(signedOut.code, "not_signed_in")
  assert.match(signedOut.message, /Sign in to the eclume app/)

  const unknown = dictation.parseAnswer('{"error":"http_502"}', { code: 1 })
  assert.equal(unknown.code, "http_502")
  assert.match(unknown.message, /http_502/)
})

test("a binary that did not start, timed out or answered garbage fails readably", () => {
  assert.equal(dictation.parseAnswer("", { error: "No such file or directory" }).code, "binary_missing")
  assert.equal(dictation.parseAnswer("", { timedOut: true }).code, "timeout")
  assert.equal(dictation.parseAnswer("", { code: 1 }).code, "bad_answer")
  assert.equal(dictation.parseAnswer("not json", { code: 0 }).code, "bad_answer")
  assert.equal(dictation.parseAnswer('{"language":"en"}', { code: 0 }).code, "bad_answer")
  assert.equal(dictation.parseAnswer('{"text":"   "}', { code: 0 }).code, "empty_text")
})

test("only the last stdout line is read", () => {
  const stdout = 'warming up\r\n{"text":"hello"}\r\n'
  assert.deepEqual(dictation.parseAnswer(stdout, { code: 0 }), { ok: true, text: "hello" })
})

test("the keybind toggles: start, then stop on the second press", () => {
  let step = dictation.next(undefined, "toggle")
  assert.equal(step.action, "start")
  assert.deepEqual(step.state, { name: "recording", mode: "toggle" })
  // A release means nothing to a toggle.
  assert.equal(dictation.next(step.state, "holdEnd").action, "none")
  step = dictation.next(step.state, "toggle")
  assert.equal(step.action, "stop")
  assert.equal(step.state.name, "transcribing")
  step = dictation.next(step.state, "done")
  assert.deepEqual(step, { state: { name: "idle" }, action: "none" })
})

test("the pill records while held and stops on release", () => {
  let step = dictation.next({ name: "idle" }, "holdStart")
  assert.equal(step.action, "start")
  assert.deepEqual(step.state, { name: "recording", mode: "hold" })
  assert.equal(dictation.next(step.state, "holdStart").action, "none")
  step = dictation.next(step.state, "holdEnd")
  assert.equal(step.action, "stop")
  assert.equal(step.state.name, "transcribing")
})

test("the ceiling stops a recording, and nothing starts while transcribing", () => {
  const recording = { name: "recording", mode: "toggle" }
  assert.equal(dictation.next(recording, "limit").action, "stop")
  const transcribing = { name: "transcribing" }
  for (const event of ["toggle", "holdStart", "holdEnd", "limit"]) {
    assert.deepEqual(dictation.next(transcribing, event), { state: transcribing, action: "none" })
  }
  assert.deepEqual(dictation.next(recording, "startFailed"), { state: { name: "idle" }, action: "none" })
  assert.deepEqual(dictation.next({ name: "idle" }, "holdEnd"), { state: { name: "idle" }, action: "none" })
})

test("the pill names the state and the level", () => {
  assert.equal(dictation.pillLabel({ name: "idle" }, 0), "Dictate")
  assert.equal(dictation.pillLabel({ name: "recording", mode: "hold" }, 0.424), "Listening 42%")
  assert.equal(dictation.pillLabel({ name: "recording", mode: "toggle" }, 3), "Listening 100%")
  assert.equal(dictation.pillLabel({ name: "transcribing" }, 0.5), "Transcribing…")
})
