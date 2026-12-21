// eclume dictation, the window half: a keybind or a click on the composer pill toggles recording;
// the clip goes to the eclume desktop binary (`--dictate-stdin`), which sends it to the account's
// eclume server, and the raw text lands at the prompt's caret, never sent. Every dictation ends:
// the capture and the answer have the plugin's own limits, and a click on `Transcribing…` cancels.
// Neither the audio nor the text is logged; the debug trail carries stages, durations and sizes
// only (docs/standards/api/dictation.md §Privacy).
// Contract: docs/standards/code/desktop-interface.md §The OpenCode plugin.
const plugin = require("@opencode/plugin")
const config = require("./config.js")
const dictation = require("./lib/dictation.js")

const TITLE = "eclume dictation"
const KEYBIND = "mod+shift+e"
const TOGGLE_COMMAND = "eclume-dictation.toggle"
const TICK_MS = 250

const debug = (message) => console.debug(`[eclume-dictation] ${message}`)
const delay = (seconds, fn) => task.delay(seconds, fn)
const cancelTask = (handle) => task.cancel(handle)

module.exports = plugin.defineWindow((ctx) => {
  const Audio = ctx.GetService("Audio")
  const Process = ctx.GetService("Process")
  const Composer = ctx.GetService("Composer")
  const Commands = ctx.GetService("Commands")
  const Toast = ctx.GetService("Toast")

  let state = { name: "idle" }
  // Each dictation's number: a cancelled or superseded one finds it changed and does nothing.
  let run = 0
  let capture = null
  let starting = Promise.resolve()
  let levelConnection = null
  let limitTask = null
  let ticker = null
  let startedAt = 0
  let lastSoundAt = 0
  let proc = null
  let pill = null

  const refresh = () => {
    if (pill) pill.Refresh()
  }

  const keys = () => {
    try {
      return dictation.formatKeys(Commands.Keybind(TOGGLE_COMMAND))
    } catch (_err) {
      return ""
    }
  }

  const releaseCapture = () => {
    if (levelConnection) levelConnection.Disconnect()
    if (limitTask) cancelTask(limitTask)
    if (ticker) clearInterval(ticker)
    levelConnection = null
    limitTask = null
    ticker = null
  }

  const dispatch = (event) => {
    const step = dictation.next(state, event)
    state = step.state
    if (step.action === "start") starting = start()
    else if (step.action === "stop") task.spawn(stop)
    else if (step.action === "discard") discard()
    else if (step.action === "abort") abort()
    refresh()
  }

  async function start() {
    const mine = ++run
    startedAt = Date.now()
    lastSoundAt = 0
    ticker = setInterval(refresh, TICK_MS)
    let handle = null
    try {
      handle = await Audio.StartCaptureAsync(dictation.captureOptions())
    } catch (_err) {
      handle = null
    }
    if (mine !== run) {
      if (handle) handle.Cancel()
      return
    }
    if (!handle) {
      releaseCapture()
      Toast.Error(TITLE, "The microphone could not be opened.")
      dispatch("startFailed")
      return
    }
    capture = handle
    startedAt = Date.now()
    levelConnection = handle.Level.Connect((value) => {
      if (value > dictation.SOUND_LEVEL) lastSoundAt = Date.now()
    })
    limitTask = delay(dictation.MAX_SECONDS, () => dispatch("limit"))
  }

  // Cancel while recording: drop the capture, send nothing.
  function discard() {
    run += 1
    const handle = capture
    capture = null
    releaseCapture()
    if (handle) handle.Cancel()
    debug("recording cancelled")
  }

  // Cancel while transcribing: kill the binary; its answer, if any, is ignored.
  function abort() {
    run += 1
    if (proc) proc.Kill()
    proc = null
    debug("transcription cancelled")
  }

  // The binary answers once, on its last stdout line; stderr is never read, so nothing it may
  // print reaches the plugin. The plugin's own limit kills it if the host never reports its exit.
  function transcribe(wav) {
    const spawnedAt = Date.now()
    const answered = new Promise((resolve) => {
      let stdout = ""
      proc = Process.Spawn(dictation.spawnSpec(config.binary))
      proc.Output.Connect((stream, chunk) => {
        if (stream === "stdout") stdout += chunk.endsWith("\n") ? chunk : `${chunk}\n`
      })
      proc.Exited.Once((exit) => {
        debug(`binary exited in ${Date.now() - spawnedAt} ms code=${exit.code} timedOut=${exit.timedOut}`)
        resolve(dictation.parseAnswer(stdout, exit))
      })
      proc.WriteBytes(wav, true)
    })
    return dictation.race(answered, dictation.ANSWER_TIMEOUT_SECONDS, delay, cancelTask, () => {
      debug(`no exit after ${dictation.ANSWER_TIMEOUT_SECONDS} s: killing the binary`)
      if (proc) proc.Kill()
      return { ok: false, code: "timeout", message: dictation.messageFor("timeout") }
    })
  }

  async function stop() {
    const mine = run
    await starting
    const handle = capture
    capture = null
    releaseCapture()
    try {
      if (mine !== run) {
        if (handle) handle.Cancel()
        return
      }
      if (!handle) return
      debug("stop requested")
      const stoppedAt = Date.now()
      const wav = await dictation.race(handle.StopAsync(), dictation.STOP_TIMEOUT_SECONDS, delay, cancelTask, () => {
        handle.Cancel()
        return null
      })
      if (mine !== run) return
      if (!wav) {
        debug(`capture did not stop in ${dictation.STOP_TIMEOUT_SECONDS} s`)
        Toast.Error(TITLE, dictation.messageFor("stop_timeout"))
        return
      }
      debug(`capture stopped in ${Date.now() - stoppedAt} ms, ${wav.length} B`)
      if (dictation.tooShort(wav)) {
        Toast.Info(TITLE, dictation.messageFor("too_short"))
        return
      }
      const answer = await transcribe(wav)
      if (mine !== run) return
      if (!answer.ok) {
        Toast.Error(TITLE, answer.message)
      } else if (!Composer.Active()) {
        Toast.Error(TITLE, "The prompt closed before the text arrived.")
      } else {
        Composer.InsertText(answer.text)
        Composer.Focus()
      }
    } catch (_err) {
      if (mine === run) Toast.Error(TITLE, "Dictation failed.")
    } finally {
      proc = null
      if (mine === run) dispatch("done")
    }
  }

  // Starting needs a prompt to put the text in; stopping and cancelling always go through.
  const request = (event) => {
    if (state.name === "idle" && !Composer.Active()) {
      Toast.Info(TITLE, "Open a prompt to dictate.")
      return
    }
    dispatch(event)
  }

  ctx.AddCommand({
    id: "toggle",
    title: "eclume: Dictate into the prompt",
    description: "Press to record, press again to put the transcription at the caret.",
    keywords: "dictation voice speech microphone transcribe",
    group: TITLE,
    bind: KEYBIND,
    editable: true,
    run: () => request("toggle"),
  })

  ctx.AddCommand({
    id: "cancel",
    title: "eclume: Cancel dictation",
    description: "Drops the recording or the transcription in progress; nothing is inserted.",
    keywords: "dictation voice cancel stop",
    group: TITLE,
    run: () => dispatch("cancel"),
  })

  pill = ctx.AddComposerPill({
    id: "dictate",
    show: () => {
      const now = Date.now()
      return dictation.pillView(state, {
        elapsedMs: state.name === "recording" ? now - startedAt : 0,
        heard: dictation.heardRecently(lastSoundAt, now),
        keys: keys(),
      })
    },
    run: () => {
      if (state.name === "transcribing") dispatch("cancel")
      else request("toggle")
    },
  })
})
