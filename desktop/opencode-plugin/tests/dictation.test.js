// The plugin's pure logic: `node --test desktop/opencode-plugin/tests/` (the desktop pillar).
const test = require("node:test")
const assert = require("node:assert/strict")
const Module = require("node:module")

const dictation = require("../lib/dictation.js")

test("the binary runs alone with its fixed flag and stdin kept for the clip", () => {
  assert.deepEqual(dictation.spawnSpec("/opt/eclume/eclume"), {
    program: "/opt/eclume/eclume",
    args: ["--dictate-stdin"],
    keepStdin: true,
    timeout: 400,
  })
  assert.throws(() => dictation.spawnSpec(""))
  assert.throws(() => dictation.spawnSpec(undefined))
})

test("the warm-up keeps no stdin, so an older binary finds no clip and asks the server nothing", () => {
  assert.deepEqual(dictation.warmUpSpec("/opt/eclume/eclume"), {
    program: "/opt/eclume/eclume",
    args: ["--dictate-stdin", "--warm-up"],
    timeout: 15,
  })
})

test("only a model that is loading is news", () => {
  assert.equal(dictation.modelLoading('{"model":"loading"}\n'), true)
  assert.equal(dictation.modelLoading('noise\r\n{"model":"loading"}\r\n'), true)
  const quiet = ['{"model":"ready"}', '{"model":"unavailable"}', '{"model":"held"}', '{"error":"empty_audio"}']
  for (const stdout of [...quiet, "", undefined, "not json", "null"]) {
    assert.equal(dictation.modelLoading(stdout), false, String(stdout))
  }
})

test("the capture is the WAV the server accepts, capped at 5 minutes", () => {
  assert.deepEqual(dictation.captureOptions(), {
    format: "wav",
    sampleRate: 16000,
    channels: 1,
    maxSeconds: 300,
  })
  // It fits under the server's 10 MiB ceiling, and under the 600 s the host clamps a capture to.
  const bytes = 44 + dictation.MAX_SECONDS * dictation.SAMPLE_RATE * dictation.CHANNELS * 2
  assert.equal(bytes, 9_600_044)
  assert.ok(bytes <= 10 * 1024 * 1024 && dictation.MAX_SECONDS <= 600)
  assert.equal(dictation.reachedLimit(0, 299_999), false)
  assert.equal(dictation.reachedLimit(0, 300_000), true)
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
  // A keyring that cannot be read is not a missing sign-in.
  const unreadable = dictation.parseAnswer('{"error":"credential_unreadable"}\n', { code: 1 })
  assert.match(unreadable.message, /system keyring/)

  // An older server refuses a long clip by its size (the edge without a body to read a code from).
  for (const code of ["audio_too_long", "audio_too_large", "payload_too_large", "http_413"]) {
    assert.match(dictation.parseAnswer(`{"error":"${code}"}`, { code: 1 }).message, /longer than the server accepts/)
  }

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
  const loading = dictation.pillView({ name: "transcribing" }, { loadingModel: true })
  assert.equal(loading.label, "Loading the model…")
  assert.match(loading.title, /Click to cancel/)
  assert.equal(dictation.pillView({ name: "recording" }, { loadingModel: true }).label, "Dictating 0:00 · click to stop")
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

// --- the window half (init.js) over a fake host -------------------------------------------------

/** Loads init.js with the host's services, its scheduler on a virtual clock and its processes kept. */
function openWindow({ takesClip = true, spawnWarmUp = () => {}, clipBytes = 44 + 32000, slowStop = false } = {}) {
  const host = { now: 0, timers: [], spawned: [], toasts: [], inserted: [], commands: {}, captures: 0, composerOpen: true, pills: {} }
  const signal = () => {
    const listeners = []
    return {
      Connect: (fn) => listeners.push(fn) && { Disconnect() {} },
      Once: (fn) => listeners.push(fn),
      fire: (...args) => listeners.forEach((fn) => fn(...args)),
    }
  }
  const services = {
    Audio: {
      StartCaptureAsync: async (options) => {
        host.captures += 1
        host.captureOptions = options
        const StopAsync = () =>
          slowStop
            ? new Promise((resolve) => (host.stopped = () => resolve(new Uint8Array(clipBytes))))
            : Promise.resolve(new Uint8Array(clipBytes))
        return { Level: signal(), StopAsync, Cancel() {} }
      },
    },
    Process: {
      Spawn(spec) {
        const warm = spec.args.includes("--warm-up")
        if (warm) spawnWarmUp()
        const child = { spec, warm, kills: 0, writes: 0, Output: signal(), Exited: signal() }
        child.WriteBytes = (bytes) => {
          child.writes += 1
          child.written = bytes.length
          child.bytes = bytes
          return takesClip
        }
        child.exit = (exit) => {
          if (child.ended) return
          child.ended = true
          child.Exited.fire({ code: 0, timedOut: false, killed: false, ...exit })
        }
        child.Kill = () => {
          child.kills += 1
          child.exit({ code: null, killed: true })
        }
        child.answer = (line, code = 0) => {
          child.Output.fire("stdout", line)
          child.exit({ code })
        }
        host.spawned.push(child)
        return child
      },
    },
    Composer: { Active: () => host.composerOpen, InsertText: (text) => host.inserted.push(text), Focus() {} },
    Commands: { Keybind: () => "" },
    Toast: { Error: (_title, text) => host.toasts.push(text), Info: (_title, text) => host.toasts.push(text) },
  }
  const context = {
    GetService: (name) => services[name],
    AddCommand: (command) => {
      host.commands[command.id] = command.run
    },
    Disposing: { Connect: (fn) => (host.dispose = fn) },
    AddComposerPill: (pill) => {
      host.pills[pill.id] = pill
      if (pill.id === "dictate") host.pill = pill
      else host.retryPill = pill
      return { Refresh() {} }
    },
  }
  global.task = {
    spawn: (fn) => fn(),
    delay: (seconds, fn) => {
      const timer = { at: host.now + seconds, fn }
      host.timers.push(timer)
      return timer
    },
    cancel: (timer) => {
      host.timers = host.timers.filter((other) => other !== timer)
    },
  }
  host.settle = async () => {
    for (let turn = 0; turn < 5; turn += 1) await new Promise(setImmediate)
  }
  /** Runs what is due in the next `seconds`, in order, letting promises settle after each. */
  host.pass = async (seconds) => {
    const until = host.now + seconds
    for (;;) {
      await host.settle()
      const [timer] = host.timers.filter((other) => other.at <= until + 1e-9).sort((a, b) => a.at - b.at)
      if (!timer) break
      host.now = timer.at
      global.task.cancel(timer)
      timer.fn()
    }
    host.now = until
  }
  host.press = async () => {
    host.commands.toggle()
    await host.settle()
  }
  host.label = () => host.pill.show().label
  host.warm = () => host.spawned.filter((child) => child.warm)
  host.dictations = () => host.spawned.filter((child) => !child.warm)

  const load = Module._load
  Module._load = (request, ...rest) =>
    request === "@opencode/plugin" ? { defineWindow: (define) => define } : load(request, ...rest)
  try {
    delete require.cache[require.resolve("../init.js")]
    require("../init.js")(context)
  } finally {
    Module._load = load
  }
  return host
}

test("a recording warms the model once, and a clip of a loaded model never names a load", async () => {
  const host = openWindow()
  await host.press()
  assert.equal(host.captures, 1)
  assert.equal(host.spawned.length, 1)
  host.warm()[0].answer('{"model":"ready"}')
  await host.press()
  assert.deepEqual(host.spawned.map((child) => child.warm), [true, false])
  await host.pass(10)
  assert.equal(host.label(), "Transcribing…")
  host.dictations()[0].answer('{"text":"hello"}')
  await host.settle()
  assert.deepEqual(host.inserted, ["hello"])
  assert.equal(host.label(), "Dictate")
})

test("a wait for a model that is loading is named after 2 s, for that dictation only", async () => {
  const host = openWindow()
  await host.press()
  host.warm()[0].answer('{"model":"loading"}')
  await host.press()
  assert.equal(host.label(), "Transcribing…")
  await host.pass(1.9)
  assert.equal(host.label(), "Transcribing…")
  await host.pass(0.2)
  assert.equal(host.label(), "Loading the model…")
  await host.pass(90)
  host.dictations()[0].answer('{"text":"hello"}')
  await host.settle()
  assert.deepEqual([host.inserted, host.toasts], [["hello"], []])

  await host.press()
  await host.press()
  await host.pass(5)
  assert.equal(host.label(), "Transcribing…", "its own warm-up said nothing yet")
  host.warm()[1].answer('{"model":"loading"}')
  assert.equal(host.label(), "Loading the model…", "a late answer still counts for its dictation")
  host.commands.cancel()
  await host.settle()
})

test("a warm-up that fails, whatever way, changes nothing in the dictation", async () => {
  const failures = [
    (host) => host.warm()[0].answer('{"error":"empty_audio"}', 1), // a binary from before it
    (host) => host.warm()[0].answer('{"error":"not_found"}', 1), // a server from before it
    (host) => host.warm()[0].exit({ code: null, error: "No such file or directory" }),
    (host) => host.warm()[0].exit({ code: null, timedOut: true }),
    () => {}, // it never ends
  ]
  for (const fail of failures) {
    const host = openWindow()
    await host.press()
    fail(host)
    await host.press()
    await host.pass(5)
    assert.equal(host.label(), "Transcribing…")
    host.dictations()[0].answer('{"text":"hello"}')
    await host.settle()
    assert.deepEqual([host.inserted, host.toasts], [["hello"], []])
  }
  const host = openWindow({
    spawnWarmUp: () => {
      throw new Error("no process for you")
    },
  })
  await host.press()
  await host.press()
  host.dictations()[0].answer('{"text":"hello"}')
  await host.settle()
  assert.deepEqual([host.inserted, host.toasts], [["hello"], []])
})

test("a cancel kills the dictation's process and never the warm-up's", async () => {
  const host = openWindow()
  await host.press()
  host.commands.cancel()
  await host.settle()
  assert.equal(host.warm()[0].kills, 0, "discarding a recording kills no process")

  await host.press()
  await host.press()
  host.commands.cancel()
  await host.settle()
  assert.deepEqual(host.warm().map((child) => child.kills), [0, 0])
  assert.deepEqual(host.dictations().map((child) => child.kills), [1])
  assert.deepEqual(host.toasts, [])
})

test("a clip the host never takes still ends in 5 s, with a warm-up running or not", async () => {
  for (const running of [true, false]) {
    const host = openWindow({ takesClip: false })
    await host.press()
    if (!running) host.warm()[0].answer('{"model":"loading"}')
    await host.press()
    await host.pass(4.9)
    assert.deepEqual(host.toasts, [])
    await host.pass(0.2)
    assert.deepEqual(host.toasts, [dictation.failureMessage("clip_not_delivered")])
    assert.equal(host.label(), "Dictate")
    assert.deepEqual([host.warm()[0].kills, host.dictations()[0].kills], [0, 1])
  }
})

test("the plugin's own answer limit kills the dictation alone, and a warm-up's end ends nothing", async () => {
  const host = openWindow()
  await host.press()
  await host.press()
  await host.pass(100)
  host.warm()[0].exit({ code: null, timedOut: true })
  await host.settle()
  assert.equal(host.dictations()[0].kills, 0)
  await host.pass(304)
  assert.deepEqual(host.toasts, [])
  await host.pass(2)
  assert.deepEqual(host.toasts, [dictation.failureMessage("timeout")])
  assert.deepEqual([host.warm()[0].kills, host.dictations()[0].kills], [0, 1])
})

test("five minutes are recorded, handed over whole and waited for as long as the server does", async () => {
  const host = openWindow({ clipBytes: 9_600_044 })
  await host.press()
  assert.equal(host.captureOptions.maxSeconds, 300)
  await host.pass(299)
  assert.match(host.label(), /^Dictating /)
  assert.equal(host.dictations().length, 0, "it records until the ceiling")
  await host.pass(1.5)
  const [child] = host.dictations()
  assert.deepEqual([child.writes, child.written], [1, 9_600_044])
  await host.pass(299)
  child.answer('{"text":"five minutes of speech"}')
  await host.settle()
  assert.deepEqual([host.inserted, host.toasts], [["five minutes of speech"], []])
})

// --- the kept clip: sending a failed dictation again (spec 790) ---------------------------------

const clipOf = (seconds) => new Uint8Array(44 + Math.round(seconds * 16000) * 2)

test("one clip is kept for 10 minutes, then it is gone", () => {
  assert.equal(dictation.KEEP_SECONDS, 600)
  const keeper = dictation.keeper()
  assert.equal(keeper.has(0), false)
  const first = clipOf(1)
  const second = clipOf(2)
  keeper.keep(first, { code: "unreachable" }, 1_000)
  keeper.keep(second, { code: "timeout" }, 2_000)
  assert.equal(keeper.peek(2_000).wav, second, "a newer clip replaces the older")
  assert.equal(keeper.has(601_999), true)
  assert.equal(keeper.has(602_000), false)
  assert.equal(keeper.peek(0), null, "an expired clip is dropped, not hidden")
})

test("a kept clip is handed over once, and dropped on demand", () => {
  const keeper = dictation.keeper()
  keeper.keep(clipOf(1), { code: "unreachable" }, 0)
  assert.equal(keeper.take(1).code, "unreachable")
  assert.equal(keeper.take(1), null)
  keeper.keep(clipOf(1), { code: "unreachable" }, 0)
  keeper.clear()
  assert.equal(keeper.has(1), false)
})

test("each failure says whether sending the same clip again can work", () => {
  const now = ["unreachable", "timeout", "rate_limited", "dictation_unavailable", "clip_not_delivered", "bad_answer", "prompt_closed", "client_unavailable", "stdin_unreadable", "internal_error", "http_502", "http_408", "http_429", "something_new"]
  const fix = ["not_signed_in", "no_server", "ca_changed", "credential_unreadable", "config_unreadable", "no_config_dir", "binary_missing", "unauthorized", "insufficient_scope", "http_401", "http_403"]
  const never = ["audio_too_long", "audio_too_large", "payload_too_large", "http_413", "empty_audio", "empty_text", "too_short", "unsupported_media_type", "quota_exceeded", "http_400", "http_404", "http_422"]
  for (const code of now) assert.equal(dictation.retryKind(code), "now", code)
  for (const code of fix) assert.equal(dictation.retryKind(code), "after_fix", code)
  for (const code of never) assert.equal(dictation.retryKind(code), "never", code)
})

test("the failure message says what it means for sending again", () => {
  assert.match(dictation.failureMessage("unreachable"), /could not be reached\. .*send it again.*10 minutes/i)
  assert.match(dictation.failureMessage("not_signed_in"), /Sign in .*After fixing that.*10 minutes/)
  for (const code of ["audio_too_long", "quota_exceeded", "empty_text", "http_404"]) {
    assert.match(dictation.failureMessage(code), /was not kept/, code)
    assert.doesNotMatch(dictation.failureMessage(code), /send it again/i, code)
  }
})

test("retry leaves idle only, so the clip is never sent twice at once", () => {
  assert.deepEqual(dictation.next({ name: "idle" }, "retry"), { state: { name: "transcribing" }, action: "retry" })
  for (const name of ["recording", "transcribing"]) {
    assert.deepEqual(dictation.next({ name }, "retry"), { state: { name }, action: "none" })
  }
})

test("the retry pill offers to send only what could work, and hides otherwise", () => {
  assert.equal(dictation.retryPillView(null), null)
  const now = dictation.retryPillView({ code: "unreachable" })
  assert.equal(now.label, "Send again")
  assert.match(now.title, /could not be reached.*same recording/)
  const fix = dictation.retryPillView({ code: "not_signed_in" })
  assert.equal(fix.label, "Recording kept")
  assert.equal(fix.tone, "warning")
  assert.match(fix.title, /Sign in/)
  const cancelled = dictation.retryPillView({ code: "cancelled" })
  assert.equal(cancelled.label, "Send cancelled dictation")
})

/** Speaks one dictation of the host's clip and hands the binary's `line` back. */
async function dictate(host, line, code = 1) {
  await host.press()
  await host.press()
  host.dictations().at(-1).answer(line, code)
  await host.settle()
}

const unreachable = '{"error":"unreachable"}'

test("a failed dictation is sent again from the pill: the same clip, inserted once", async () => {
  const host = openWindow()
  assert.equal(host.retryPill.show(), null)
  await dictate(host, unreachable)
  assert.deepEqual(host.toasts, [dictation.failureMessage("unreachable")])
  assert.equal(host.retryPill.show().label, "Send again")

  host.retryPill.run()
  await host.settle()
  assert.equal(host.label(), "Transcribing…")
  assert.equal(host.retryPill.show(), null, "nothing is offered while it is being sent")
  host.commands.retry()
  await host.settle()
  assert.equal(host.dictations().length, 2, "never twice at once")
  const [first, second] = host.dictations()
  assert.deepEqual(second.spec.args, ["--dictate-stdin"])
  assert.equal(second.bytes, first.bytes, "the very same clip")
  assert.equal(host.captures, 1)

  second.answer('{"text":"hello"}')
  await host.settle()
  assert.deepEqual(host.inserted, ["hello"])
  assert.equal(host.retryPill.show(), null, "delivered: dropped")
  host.commands.retry()
  await host.settle()
  assert.equal(host.dictations().length, 2)
  assert.match(host.toasts.at(-1), /No recording is kept/)
})

test("nothing is sent again by itself, and a failed re-send keeps the clip", async () => {
  const host = openWindow()
  await dictate(host, unreachable)
  await host.pass(500)
  assert.equal(host.dictations().length, 1)
  host.commands.retry()
  await host.settle()
  host.dictations()[1].answer(unreachable, 1)
  await host.settle()
  await host.pass(599)
  assert.equal(host.retryPill.show().label, "Send again")
  await host.pass(2)
  assert.equal(host.retryPill.show(), null, "10 minutes")
})

test("a refusal that will repeat keeps nothing", async () => {
  for (const line of ['{"error":"audio_too_long"}', '{"text":"  "}', '{"error":"quota_exceeded"}']) {
    const host = openWindow()
    await dictate(host, line)
    assert.equal(host.retryPill.show(), null, line)
    assert.match(host.toasts[0], /was not kept/)
  }
  const host = openWindow()
  await dictate(host, unreachable)
  host.commands.retry()
  await host.settle()
  host.dictations()[1].answer('{"error":"audio_too_long"}', 1)
  await host.settle()
  assert.equal(host.retryPill.show(), null)
})

test("a sign-in refusal keeps the clip without offering it as if it would work", async () => {
  const host = openWindow()
  await dictate(host, '{"error":"not_signed_in"}')
  assert.equal(host.retryPill.show().label, "Recording kept")
})

test("a clip the host never takes, or a prompt that closed, is kept", async () => {
  const stuck = openWindow({ takesClip: false })
  await stuck.press()
  await stuck.press()
  await stuck.pass(6)
  assert.equal(stuck.retryPill.show().label, "Send again")

  const closed = openWindow()
  await closed.press()
  await closed.press()
  closed.composerOpen = false
  closed.dictations()[0].answer('{"text":"hello"}')
  await closed.settle()
  assert.equal(closed.retryPill.show().label, "Send again")
  closed.commands.retry()
  await closed.settle()
  assert.equal(closed.dictations().length, 1, "with no prompt it stays kept")
  assert.equal(closed.retryPill.show().label, "Send again")
})

test("a new recording drops the kept clip, and so does the drop command", async () => {
  const host = openWindow()
  await dictate(host, unreachable)
  await host.press()
  assert.equal(host.retryPill.show(), null)
  host.commands.cancel()
  await host.settle()
  assert.equal(host.retryPill.show(), null, "a short cancel keeps nothing and brings nothing back")

  await dictate(host, unreachable)
  host.commands.discard()
  await host.settle()
  assert.equal(host.retryPill.show(), null)
  assert.equal(host.timers.filter((timer) => timer.at - host.now > 500).length, 0, "no timer holds it")
})

test("disposing the plugin drops the clip and keeps no other", async () => {
  const host = openWindow()
  await dictate(host, unreachable)
  host.dispose()
  assert.equal(host.retryPill.show(), null)

  const sending = openWindow()
  await sending.press()
  await sending.press()
  sending.dispose()
  await sending.settle()
  assert.equal(sending.dictations()[0].kills, 1)
  assert.equal(sending.retryPill.show(), null)
  assert.deepEqual(sending.toasts, [])
})

test("a cancel of 5 s or more keeps the clip, recording or transcribing, and inserts nothing", async () => {
  const long = 44 + 6 * 32000
  const recording = openWindow({ clipBytes: long })
  await recording.press()
  await recording.pass(6)
  recording.commands.cancel()
  await recording.settle()
  assert.equal(recording.dictations().length, 0, "a cancel sends nothing")
  assert.equal(recording.retryPill.show().label, "Send cancelled dictation")

  const transcribing = openWindow({ clipBytes: long })
  await transcribing.press()
  await transcribing.press()
  transcribing.commands.cancel()
  await transcribing.settle()
  assert.equal(transcribing.retryPill.show().label, "Send cancelled dictation")
  transcribing.commands.retry()
  await transcribing.settle()
  transcribing.commands.cancel()
  await transcribing.settle()
  assert.equal(transcribing.retryPill.show().label, "Send cancelled dictation", "a cancelled re-send keeps it")
  assert.deepEqual([transcribing.inserted, transcribing.toasts], [[], []])

  const short = openWindow()
  await short.press()
  await short.press()
  short.commands.cancel()
  await short.settle()
  assert.equal(short.retryPill.show(), null)
})

test("a cancel before the capture has stopped still keeps a long clip", async () => {
  const host = openWindow({ clipBytes: 44 + 6 * 32000, slowStop: true })
  await host.press()
  await host.press()
  host.commands.cancel()
  await host.settle()
  host.stopped()
  await host.settle()
  assert.equal(host.dictations().length, 0)
  assert.equal(host.retryPill.show().label, "Send cancelled dictation")
})

/** A failed dictation of `clipBytes`, sent again and then dropped while it is being sent. */
async function dropDuringResend(options) {
  const host = openWindow(options)
  await dictate(host, unreachable)
  host.commands.retry()
  await host.settle()
  host.commands.discard()
  await host.settle()
  return host
}

test("a recording dropped during a re-send stays dropped, whatever comes after", async () => {
  const outcomes = {
    "a failure": (host, child) => child.answer(unreachable, 1),
    "a refusal to fix": (host, child) => child.answer('{"error":"not_signed_in"}', 1),
    "a text": (host, child) => child.answer('{"text":"dropped words"}'),
    "a text with no prompt": (host, child) => {
      host.composerOpen = false
      child.answer('{"text":"dropped words"}')
    },
    "a crash": (host, child) => child.exit({ code: null, error: "gone" }),
    "a cancel": (host) => host.commands.cancel(),
    "no answer at all": () => {},
  }
  for (const [name, outcome] of Object.entries(outcomes)) {
    const host = await dropDuringResend({ clipBytes: 44 + 6 * 32000 })
    const child = host.dictations()[1]
    assert.equal(child.kills, 1, `${name}: the send is stopped`)
    assert.equal(host.label(), "Dictate", name)
    const toasts = host.toasts.length
    outcome(host, child)
    await host.settle()
    await host.pass(700)
    assert.equal(host.retryPill.show(), null, name)
    assert.deepEqual([host.inserted, host.toasts.length], [[], toasts], name)
  }
})

test("a re-send whose clip the host has not taken yet hands nothing over once dropped", async () => {
  const host = openWindow({ takesClip: false })
  await host.press()
  await host.press()
  await host.pass(6)
  host.commands.retry()
  await host.settle()
  host.commands.discard()
  await host.settle()
  const child = host.dictations()[1]
  const writes = child.writes
  await host.pass(700)
  assert.equal(child.writes, writes)
  assert.equal(host.retryPill.show(), null)
})

test("a drop right after a cancel, the capture still stopping, keeps nothing", async () => {
  for (const stopped of [false, true]) {
    const host = openWindow({ clipBytes: 44 + 6 * 32000, slowStop: true })
    await host.press()
    if (stopped) await host.press()
    host.commands.cancel()
    await host.settle()
    host.commands.discard()
    host.stopped()
    await host.settle()
    assert.equal(host.retryPill.show(), null, stopped ? "cancelled while stopping" : "cancelled while recording")
  }
})

test("dropping does not stop a first dictation: nothing of it is kept yet", async () => {
  const host = openWindow()
  await host.press()
  await host.press()
  host.commands.discard()
  host.dictations()[0].answer('{"text":"hello"}')
  await host.settle()
  assert.deepEqual(host.inserted, ["hello"])
})

// The codes `POST /dictation/transcriptions` can answer a PAT, with their status: the server's
// routes and `problems.py`, and the `ProblemCode` enum of the contract.
const SERVER_CODES = [
  [401, "unauthorized", "after_fix"],
  [403, "insufficient_scope", "after_fix"],
  [403, "forbidden", "after_fix"],
  [403, "session_required", "after_fix"],
  [403, "notice_required", "after_fix"],
  [403, "account_mismatch", "after_fix"],
  [403, "quota_exceeded", "never"],
  [404, "not_found", "never"],
  [405, "method_not_allowed", "never"],
  [413, "payload_too_large", "never"],
  [415, "unsupported_media_type", "never"],
  [422, "audio_too_long", "never"],
  [422, "validation_failed", "never"],
  [429, "rate_limited", "now"],
  [500, "internal_error", "now"],
  [503, "dictation_unavailable", "now"],
]

test("each code the server answers falls in the kind of its status, with or without it", () => {
  for (const [status, code, kind] of SERVER_CODES) {
    assert.equal(dictation.retryKind(code, status), kind, code)
    // An app from before it printed the status.
    assert.equal(dictation.retryKind(code), kind, `${code}, no status`)
  }
})

test("a code the plugin does not know is judged by its status, and kept without one", () => {
  const cases = [[400, "never"], [401, "after_fix"], [403, "after_fix"], [404, "never"], [408, "now"], [409, "never"], [429, "now"], [500, "now"], [502, "now"]]
  for (const [status, kind] of cases) {
    assert.equal(dictation.retryKind("error", status), kind, `error ${status}`)
    assert.equal(dictation.retryKind("a_later_code", status), kind, `a_later_code ${status}`)
  }
  for (const code of ["error", "a_later_code"]) assert.equal(dictation.retryKind(code), "now", code)
})

test("the answer's status reaches the failure, and only a number is one", () => {
  const read = (line) => dictation.parseAnswer(line, { code: 1 })
  assert.equal(read('{"error":"a_later_code","status":404}').status, 404)
  assert.equal(read('{"error":"a_later_code","status":"404"}').status, undefined)
  assert.equal(read('{"error":"unreachable"}').status, undefined)
  assert.match(dictation.failureMessage("a_later_code", 404), /a_later_code.*was not kept/)
  assert.match(dictation.failureMessage("a_later_code", 403), /does not allow.*After fixing that/)
  assert.match(dictation.failureMessage("a_later_code"), /a_later_code.*send it again/)
  assert.equal(dictation.retryPillView({ code: "a_later_code", status: 403 }).label, "Recording kept")
  assert.equal(dictation.retryPillView({ code: "a_later_code" }).label, "Send again")
})

test("a refusal for good by the server's code or status keeps nothing in the window", async () => {
  for (const line of ['{"error":"not_found","status":404}', '{"error":"validation_failed"}', '{"error":"a_later_code","status":409}']) {
    const host = openWindow()
    await dictate(host, line)
    assert.equal(host.retryPill.show(), null, line)
    assert.match(host.toasts[0], /was not kept/, line)
  }
  const host = openWindow()
  await dictate(host, '{"error":"a_later_code","status":403}')
  assert.equal(host.retryPill.show().label, "Recording kept")
  assert.match(host.retryPill.show().title, /does not allow/)
})

test("the keyring text covers a locked, a silent and an asking keyring", () => {
  const message = dictation.messageFor("credential_unreadable")
  assert.match(message, /unlock/i)
  assert.match(message, /asks, allow/i)
  assert.match(message, /does not answer, restart/i)
})

test("every refusal kept until a fix says what to do, never a bare code", () => {
  const codes = ["not_signed_in", "no_server", "ca_changed", "credential_unreadable", "config_unreadable", "no_config_dir", "binary_missing", "unauthorized", "insufficient_scope", "forbidden", "session_required", "notice_required", "account_mismatch", "http_401", "http_403"]
  for (const code of codes) {
    assert.equal(dictation.retryKind(code), "after_fix", code)
    const message = dictation.messageFor(code)
    assert.doesNotMatch(message, new RegExp(`${code}|Dictation failed`), code)
    assert.match(message, /sign in|choose|open|restart|install/i, code)
  }
})
