// The small dictation window: session state and local history (copy, paste again). Talks to Tauri
// only through tauri.js.
import { invoke, listen } from "./tauri.js";
import { el, replace, $ } from "./dom.js";
import { applyStatic, onLocaleChange, setLocale, startLocale, t } from "./i18n.js";

let status = { phase: "idle", hold: false, stage: null };

function showError(failure) {
  const row = $("#dictation-error");
  row.hidden = !failure;
  row.textContent = failure ? String(failure) : "";
}

async function run(command, args) {
  try {
    showError(null);
    return await invoke(command, args);
  } catch (failure) {
    showError(failure || t("dictation.window.failed"));
    return null;
  }
}

function stageText() {
  const listening = `${t("dictation.window.recording")} ${status.hold ? t("dictation.window.hold") : t("dictation.window.toggle")}`;
  const texts = {
    opening: t("dictation.window.opening"),
    listening,
    transcribing: t("dictation.window.transcribing"),
    loading_model: t("dictation.window.loadingModel"),
    pasting: t("dictation.window.pasting"),
  };
  if (status.phase === "idle") return t("dictation.window.idle");
  const fallback = status.phase === "recording" ? listening : t("dictation.window.working");
  return texts[status.stage] ?? fallback;
}

function drawState() {
  const line = $("#dictation-state");
  line.dataset.phase = status.phase;
  line.dataset.stage = status.stage ?? "";
  line.textContent = stageText();
  // Cancelling while working is supported: the result is dropped instead of pasted.
  $("#dictation-cancel").hidden = status.phase === "idle";
}

function entryRow(entry) {
  // An entry from an app that still had templates keeps the text its template made.
  const text = entry.rewritten ?? entry.raw;
  return el(
    "div",
    { class: "dictation-entry", dataset: { entry: String(entry.id) } },
    el("p", { class: "dictation-text" }, text),
    el(
      "span",
      { class: "dictation-entry-actions" },
      el("button", { type: "button", class: "btn btn-secondary btn-sm", dataset: { role: "copy" },
        on: { click: () => run("dictation_copy", { text }) } }, t("dictation.window.copy")),
      el("button", { type: "button", class: "btn btn-secondary btn-sm", dataset: { role: "paste" },
        on: { click: () => run("dictation_paste", { text }) } }, t("dictation.window.paste")),
    ),
  );
}

async function readHistory() {
  const entries = (await run("dictation_history")) ?? [];
  replace($("#dictation-history"), entries.map(entryRow));
  $("#dictation-empty").hidden = entries.length > 0;
}

$("#dictation-close").addEventListener("click", () => run("dictation_close_window"));
$("#dictation-cancel").addEventListener("click", () => run("dictation_cancel"));
$("#dictation-clear").addEventListener("click", async () => {
  await run("dictation_clear_history");
  await readHistory();
});
window.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  if (status.phase !== "idle") run("dictation_cancel");
  else run("dictation_close_window");
});

onLocaleChange(() => {
  drawState();
  readHistory();
});
setLocale(startLocale());
applyStatic(document);
await listen("dictation-changed", (event) => {
  status = event.payload;
  drawState();
});
await listen("dictation-history-changed", readHistory);
status = (await run("dictation_status")) ?? status;
drawState();
await readHistory();
