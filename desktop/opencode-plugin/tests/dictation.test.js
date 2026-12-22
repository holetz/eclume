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
  assert.deepEqual(step.state, { name: "recording" })
  step = dictation.next(step.state, "toggle")
  assert.equal(step.action, "stop")
  assert.equal(step.state.name, "transcribing")
  step = dictation.next(step.state, "done")
  assert.deepEqual(step, { state: { name: "idle" }, action: "none" })
})

test("the ceiling stops a recording, and a stray press while transcribing does nothing", () => {
  const recording = { name: "recording" }
  assert.equal(dictation.next(recording, "limit").action, "stop")
  const transcribing = { name: "transcribing" }
  for (const event of ["toggle", "limit", "startFailed"]) {
    assert.deepEqual(dictation.next(transcribing, event), { state: transcribing, action: "none" })
  }
  assert.deepEqual(dictation.next(recording, "startFailed"), { state: { name: "idle" }, action: "none" })
  assert.deepEqual(dictation.next({ name: "idle" }, "done"), { state: { name: "idle" }, action: "none" })
})

test("cancel leaves recording and transcribing, so the pill can never stay stuck", () => {
  assert.deepEqual(dictation.next({ name: "recording" }, "cancel"), {
    state: { name: "idle" },
    action: "discard",
  })
  assert.deepEqual(dictation.next({ name: "transcribing" }, "cancel"), {
    state: { name: "idle" },
    action: "abort",
  })
  assert.deepEqual(dictation.next({ name: "idle" }, "cancel"), { state: { name: "idle" }, action: "none" })
})

test("a clip under 0.3 s is too short to send", () => {
  const wav = (seconds) => new Uint8Array(44 + Math.round(seconds * 16000) * 2)
  assert.equal(dictation.clipSeconds(wav(1)), 1)
  assert.equal(dictation.clipSeconds(new Uint8Array(10)), 0)
  assert.equal(dictation.clipSeconds(undefined), 0)
  assert.equal(dictation.tooShort(wav(0.1)), true)
  assert.equal(dictation.tooShort(new Uint8Array(0)), true)
  assert.equal(dictation.tooShort(wav(0.3)), false)
  assert.equal(dictation.tooShort(wav(2)), false)
  assert.match(dictation.messageFor("too_short"), /Too short/)
  assert.match(dictation.messageFor("stop_timeout"), /microphone/)
})

test("the elapsed time and the keys read as people read them", () => {
  assert.equal(dictation.formatElapsed(0), "0:00")
  assert.equal(dictation.formatElapsed(3_400), "0:03")
  assert.equal(dictation.formatElapsed(65_000), "1:05")
  assert.equal(dictation.formatKeys("mod+shift+e"), "Ctrl+Shift+E")
  assert.equal(dictation.formatKeys("meta+alt+space"), "Cmd+Alt+Space")
  assert.equal(dictation.formatKeys(""), "")
  assert.equal(dictation.formatKeys(null), "")
})

test("sound counts as heard for one second", () => {
  assert.equal(dictation.heardRecently(1_000, 1_500), true)
  assert.equal(dictation.heardRecently(1_000, 2_000), false)
  assert.equal(dictation.heardRecently(0, 500), false)
  assert.equal(dictation.heardRecently(undefined, 500), false)
})

test("the pill shows each state, the time, the keys and whether the mic hears", () => {
  assert.deepEqual(dictation.pillView({ name: "idle" }, { keys: "Ctrl+Shift+E" }), {
    label: "Dictate",
    icon: "microphone",
    title: "eclume dictation: click or Ctrl+Shift+E to dictate",
  })
  assert.deepEqual(
    dictation.pillView({ name: "recording" }, { elapsedMs: 3_200, heard: true, keys: "Ctrl+Shift+E" }),
    {
      label: "Dictating 0:03 · Ctrl+Shift+E to stop",
      icon: "waveform",
      tone: "success",
      title: "The mic hears you. Click to stop",
    },
  )
  const silent = dictation.pillView({ name: "recording" }, { elapsedMs: 0, heard: false, keys: "" })
  assert.equal(silent.label, "Dictating 0:00 · click to stop")
  assert.equal(silent.icon, "dash")
  assert.equal(silent.tone, "warning")
  assert.match(silent.title, /No sound from the mic/)
  assert.deepEqual(dictation.pillView({ name: "transcribing" }), {
    label: "Transcribing…",
    icon: "pencil-line",
    title: "Click to cancel",
  })
  assert.equal(dictation.pillView(undefined).label, "Dictate")
})

// A scheduler under the test's control, as the host's task.delay/task.cancel.
function manualClock() {
  const timers = new Map()
  let id = 0
  return {
    delay: (seconds, fn) => {
      id += 1
      timers.set(id, { seconds, fn })
      return id
    },
    cancel: (handle) => timers.delete(handle),
    fire: () => {
      for (const [handle, timer] of [...timers]) {
        timers.delete(handle)
        timer.fn()
      }
    },
    pending: () => timers.size,
  }
}

test("race settles with the promise and cancels its timer", async () => {
  const clock = manualClock()
  const value = await dictation.race(Promise.resolve("wav"), 5, clock.delay, clock.cancel, () => "late")
  assert.equal(value, "wav")
  assert.equal(clock.pending(), 0)
  await assert.rejects(
    dictation.race(Promise.reject(new Error("boom")), 5, clock.delay, clock.cancel, () => "late"),
    /boom/,
  )
  assert.equal(clock.pending(), 0)
})

test("race settles with the fallback when the promise never does", async () => {
  const clock = manualClock()
  let fellBack = 0
  const never = new Promise(() => {})
  const raced = dictation.race(never, 5, clock.delay, clock.cancel, () => {
    fellBack += 1
    return null
  })
  clock.fire()
  assert.equal(await raced, null)
  assert.equal(fellBack, 1)
})

// The host's `WriteBytes`: refuses the first `refusals` calls, then takes the clip.
function stdinAfter(refusals) {
  const stdin = { writes: 0, write: () => ++stdin.writes > refusals }
  return stdin
}

test("a clip the host takes at once is written once, with no timer left", async () => {
  const clock = manualClock()
  const stdin = stdinAfter(0)
  const delivered = dictation.deliver(stdin.write, () => true, clock.delay)
  assert.equal(stdin.writes, 1)
  assert.equal(clock.pending(), 0)
  assert.deepEqual(await delivered, { outcome: "accepted", attempts: 1 })
})

test("a clip refused until the binary starts is offered again until the host takes it", async () => {
  const clock = manualClock()
  const waits = []
  const stdin = stdinAfter(3)
  const delivered = dictation.deliver(stdin.write, () => true, (seconds, fn) => {
    waits.push(seconds)
    return clock.delay(seconds, fn)
  })
  for (let tick = 0; tick < 3; tick += 1) {
    assert.equal(clock.pending(), 1)
    clock.fire()
  }
  assert.deepEqual(await delivered, { outcome: "accepted", attempts: 4 })
  assert.equal(stdin.writes, 4)
  assert.deepEqual(waits, [0.05, 0.05, 0.05])
  assert.equal(clock.pending(), 0)
})

test("a clip the host never takes is given up after 5 s, without blaming the server", async () => {
  const clock = manualClock()
  const stdin = stdinAfter(Infinity)
  const delivered = dictation.deliver(stdin.write, () => true, clock.delay)
  let ticks = 0
  while (clock.pending() > 0) {
    clock.fire()
    ticks += 1
  }
  assert.equal(ticks, dictation.WRITE_TIMEOUT_SECONDS / dictation.WRITE_RETRY_SECONDS)
  assert.deepEqual(await delivered, { outcome: "refused", attempts: ticks + 1 })
  assert.equal(stdin.writes, ticks + 1)

  const failure = dictation.failure("clip_not_delivered")
  assert.equal(failure.ok, false)
  assert.match(failure.message, /did not pass the recording/)
  assert.doesNotMatch(failure.message, /server/)
})

test("a dictation cancelled between two tries writes nothing more", async () => {
  const clock = manualClock()
  const stdin = stdinAfter(Infinity)
  let current = true
  const delivered = dictation.deliver(stdin.write, () => current, clock.delay)
  clock.fire()
  assert.equal(stdin.writes, 2)
  current = false
  clock.fire()
  assert.deepEqual(await delivered, { outcome: "stopped", attempts: 2 })
  assert.equal(stdin.writes, 2)
  assert.equal(clock.pending(), 0)
})

test("a write that throws ends the hand-over, on the first try or a later one", async () => {
  for (const refusals of [0, 1]) {
    const clock = manualClock()
    let writes = 0
    const write = () => {
      writes += 1
      if (writes > refusals) throw new Error("the process is gone")
      return false
    }
    const delivered = dictation.deliver(write, () => true, clock.delay)
    clock.fire()
    assert.deepEqual(await delivered, { outcome: "failed", attempts: refusals + 1 })
    assert.equal(clock.pending(), 0)
  }
})

test("the plugin's own limits sit above the host's", () => {
  assert.ok(dictation.ANSWER_TIMEOUT_SECONDS > dictation.TIMEOUT_SECONDS)
  assert.ok(dictation.STOP_TIMEOUT_SECONDS > 0)
  assert.ok(dictation.WRITE_TIMEOUT_SECONDS < dictation.TIMEOUT_SECONDS)
  assert.equal(dictation.MIN_SECONDS, 0.3)
})
