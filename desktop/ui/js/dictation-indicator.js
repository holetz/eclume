// The dictation indicator (spec 627): a small window near the clock that never takes the focus.
// It follows the session's own events — `dictation-changed`, `dictation-level` and
// `dictation-outcome` — shows the result for a moment and then asks Rust to hide it.
import { invoke, listen } from "./tauri.js";
import { el, replace, $ } from "./dom.js";
import { applyStatic, onLocaleChange, setLocale, startLocale, t } from "./i18n.js";

/** The level meter's bars; `round(level × BARS)` of them are lit. */
const BARS = 12;
/** Under this level for SILENCE_MS while listening, the page hints that it hears nothing. */
const QUIET = 0.05;
const SILENCE_MS = 3000;
/** The last seconds of the clip count down instead of up. */
const COUNTDOWN_MS = 15000;
/**
 * How long each result stays before the indicator hides. A cancelled dictation hides at once,
 * unless it kept a clip: then "Undo" is offered for as long as the others linger.
 */
export const LINGER_MS = {
  pasted: 1500,
  copied: 5000,
  no_speech: 3000,
  rewrite_failed: 3000,
  failed: 6000,
  cancelled: 0,
  undo: 5000,
};

let status = { phase: "idle", stage: null, listening_since_ms: null, max_ms: null, template: null };
/** The result on screen once the session went idle, or null while it runs. */
let outcome = null;
let lastLoud = 0;
let linger = null;
let ticker = null;

const root = $("#indicator");

function bars() {
  replace($("#indicator-meter"), Array.from({ length: BARS }, () => el("span", { class: "dictation-indicator-bar" })));
}

function drawLevel(level) {
  const lit = Math.round(Math.min(Math.max(Number(level) || 0, 0), 1) * BARS);
  [...$("#indicator-meter").children].forEach((bar, index) => bar.toggleAttribute("data-lit", index < lit));
}

function clock(ms) {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

/** The session's state as one word: the page's CSS and the tests read `data-state`. */
function stateOf() {
  if (outcome) {
    if (outcome.kind === "pasted" && outcome.rewrite_failed) return "rewrite_failed";
    return outcome.kind;
  }
  if (status.phase === "idle") return "opening";
  if (status.stage) return status.stage;
  return status.phase === "recording" ? "listening" : "transcribing";
}

function outcomeText(state) {
  switch (state) {
    case "pasted":
      return [t("dictation.indicator.pasted"), outcome.max_duration ? t("dictation.indicator.maxDuration") : ""];
    case "copied":
      return [
        outcome.paste_key ? t("dictation.indicator.copiedKey", { key: outcome.paste_key }) : t("dictation.indicator.copied"),
        outcome.rewrite_failed ? t("dictation.indicator.rewriteFailed") : "",
      ];
    case "no_speech":
      return [t("dictation.indicator.noSpeech"), ""];
    case "rewrite_failed":
      return [t("dictation.indicator.pasted"), t("dictation.indicator.rewriteFailed")];
    case "failed":
      return [t("dictation.indicator.failed"), outcome.message ?? ""];
    case "cancelled":
      return [t("dictation.indicator.cancelled"), ""];
    default:
      return ["", ""];
  }
}

function texts(state) {
  if (outcome) return outcomeText(state);
  const template = status.template ?? t("dictation.window.raw");
  switch (state) {
    case "opening":
      return [t("dictation.window.opening"), template];
    case "listening":
      return [t("dictation.window.recording"), root.hasAttribute("data-silent") ? t("dictation.indicator.silent") : template];
    case "loading_model":
      return [t("dictation.window.loadingModel"), template];
    case "rewriting":
      return [t("dictation.window.rewriting", { name: status.template ?? "" }), ""];
    case "pasting":
      return [t("dictation.window.pasting"), ""];
    default:
      return [t("dictation.window.transcribing"), template];
  }
}

/** The timer and the silence hint, redrawn a few times a second while listening. */
function tick() {
  const listening = !outcome && stateOf() === "listening" && status.listening_since_ms != null;
  const now = Date.now();
  const elapsed = listening ? now - status.listening_since_ms : 0;
  const left = status.max_ms != null ? status.max_ms - elapsed : Infinity;
  const countdown = listening && left <= COUNTDOWN_MS;
  root.toggleAttribute("data-countdown", countdown);
  root.toggleAttribute("data-silent", listening && now - lastLoud >= SILENCE_MS);
  $("#indicator-timer").textContent = listening ? clock(countdown ? left : elapsed) : "";
}

function draw() {
  const state = stateOf();
  root.dataset.state = state;
  tick();
  const [text, sub] = texts(state);
  $("#indicator-text").textContent = text;
  $("#indicator-sub").textContent = sub;
  $("#indicator-sub").hidden = !sub;
  $("#indicator-cancel").hidden = Boolean(outcome);
  // The kept clip can be sent again from here: a failure retries, a cancel is undone.
  const action = $("#indicator-action");
  action.hidden = !outcome?.retry;
  action.textContent = t(outcome?.kind === "cancelled" ? "dictation.indicator.undo" : "dictation.indicator.retry");
  if (state !== "listening") drawLevel(0);
}

function stopLinger() {
  clearTimeout(linger);
  linger = null;
}

function onStatus(next) {
  const wasIdle = status.phase === "idle";
  status = { ...status, ...next };
  if (status.phase === "idle") {
    clearInterval(ticker);
    ticker = null;
  } else {
    if (wasIdle || outcome) {
      // A new dictation: the previous result goes away.
      outcome = null;
      stopLinger();
    }
    if (status.stage === "listening" && status.listening_since_ms != null && lastLoud < status.listening_since_ms) {
      lastLoud = status.listening_since_ms;
    }
    if (!ticker) ticker = setInterval(() => { tick(); draw(); }, 250);
  }
  draw();
}

function onOutcome(event) {
  stopLinger();
  if (event.kind === "cancelled" && !event.retry) {
    outcome = null;
    invoke("dictation_indicator_hide").catch(() => {});
    return;
  }
  outcome = event;
  draw();
  const key = event.kind === "cancelled" ? "undo" : stateOf();
  linger = setTimeout(() => {
    linger = null;
    invoke("dictation_indicator_hide").catch(() => {});
  }, LINGER_MS[key] ?? LINGER_MS.failed);
}

function onLevel(level) {
  if (Number(level) >= QUIET) {
    lastLoud = Date.now();
    // The hint goes the moment the microphone hears something, not at the next tick.
    if (root.hasAttribute("data-silent")) draw();
  }
  if (!outcome && stateOf() === "listening") drawLevel(level);
}

const darkTheme = window.matchMedia("(prefers-color-scheme: dark)");
function applyTheme() {
  document.documentElement.dataset.theme = darkTheme.matches ? "dark" : "light";
}
darkTheme.addEventListener("change", applyTheme);
applyTheme();

bars();
$("#indicator-cancel").addEventListener("click", () => invoke("dictation_cancel").catch(() => {}));
$("#indicator-action").addEventListener("click", () => {
  // Once: the session answers with a new status, which clears this result.
  $("#indicator-action").hidden = true;
  invoke("dictation_retry").catch(() => {});
});
onLocaleChange(draw);
setLocale(startLocale());
applyStatic(document);
await listen("dictation-changed", (event) => onStatus(event.payload));
await listen("dictation-level", (event) => onLevel(event.payload));
await listen("dictation-outcome", (event) => onOutcome(event.payload));
try {
  onStatus((await invoke("dictation_status")) ?? status);
} catch {
  draw();
}
