// eclume dictation, the window half: a keybind toggles recording and the composer pill's popover
// records while held; the clip goes to the eclume desktop binary (`--dictate-stdin`), which sends it
// to the account's eclume server, and the raw text lands at the prompt's caret, never sent. Neither
// the audio nor the text is logged (docs/standards/api/dictation.md §Privacy).
// Contract: docs/standards/code/desktop-interface.md §The OpenCode plugin.
const plugin = require("@opencode/plugin")
const ui = require("@opencode/ui")
const config = require("./config.js")
const dictation = require("./lib/dictation.js")

const TITLE = "eclume dictation"
const KEYBIND = "mod+shift+e"

module.exports = plugin.defineWindow((ctx) => {
  const Audio = ctx.GetService("Audio")
  const Process = ctx.GetService("Process")
  const Composer = ctx.GetService("Composer")
  const Toast = ctx.GetService("Toast")

  let state = { name: "idle" }
  let level = 0
  let capture = null
  let starting = Promise.resolve()
  let levelConnection = null
  let limitTask = null
  let pill = null

  const refresh = () => {
    if (pill) pill.Refresh()
  }

  const dispatch = (event) => {
    const step = dictation.next(state, event)
    state = step.state
    refresh()
    if (step.action === "start") starting = start()
    else if (step.action === "stop") task.spawn(stop)
  }

  const releaseCapture = () => {
    if (levelConnection) levelConnection.Disconnect()
    if (limitTask) task.cancel(limitTask)
    levelConnection = null
    limitTask = null
    level = 0
  }

  async function start() {
    let handle = null
    try {
      handle = await Audio.StartCaptureAsync(dictation.captureOptions())
    } catch (_err) {
      handle = null
    }
    if (!handle) {
      Toast.Error(TITLE, "The microphone could not be opened.")
      dispatch("startFailed")
      return
    }
    capture = handle
    levelConnection = handle.Level.Connect((value) => {
      level = value
      refresh()
    })
    limitTask = task.delay(dictation.MAX_SECONDS, () => dispatch("limit"))
  }

  // The binary answers once, on its last stdout line; stderr is never read, so nothing it may
  // print reaches the plugin.
  function transcribe(wav) {
    return new Promise((resolve) => {
      let stdout = ""
      const proc = Process.Spawn(dictation.spawnSpec(config.binary))
      proc.Output.Connect((stream, chunk) => {
        if (stream === "stdout") stdout += chunk.endsWith("\n") ? chunk : `${chunk}\n`
      })
      proc.Exited.Once((exit) => resolve(dictation.parseAnswer(stdout, exit)))
      proc.WriteBytes(wav, true)
    })
  }

  async function stop() {
    await starting
    const handle = capture
    capture = null
    releaseCapture()
    try {
      if (!handle) return
      const wav = await handle.StopAsync()
      const answer = await transcribe(wav)
      if (!answer.ok) {
        Toast.Error(TITLE, answer.message)
      } else if (!Composer.Active()) {
        Toast.Error(TITLE, "The prompt closed before the text arrived.")
      } else {
        Composer.InsertText(answer.text)
        Composer.Focus()
      }
    } catch (_err) {
      Toast.Error(TITLE, "Dictation failed.")
    } finally {
      dispatch("done")
    }
  }

  // Starting needs a prompt to put the text in; stopping and releasing always go through.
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

  const holdArea = () =>
    ui.col({ pad: 8, gap: 6, w: 220 }, [
      ui.box(
        {
          key: "hold",
          h: 56,
          radius: 8,
          center: true,
          cursor: "pointer",
          role: "button",
          label: "Hold to talk",
          fill: state.name === "recording" ? "surface-press" : "surface-2",
          onDrag: (event) => {
            if (event.phase === "down") request("holdStart")
            else if (event.phase === "up") dispatch("holdEnd")
          },
        },
        [ui.text(state.name === "idle" ? "Hold to talk" : dictation.pillLabel(state, level))],
      ),
      ui.text("Release to put the text at the caret; it is never sent.", {
        size: 12,
        color: "text-weak",
      }),
    ])

  pill = ctx.AddComposerPill({
    id: "dictate",
    show: () => ({
      label: dictation.pillLabel(state, level),
      icon: "microphone",
      tone: state.name === "recording" ? "danger" : undefined,
      title: TITLE,
    }),
    renderMenu: holdArea,
  })
})
