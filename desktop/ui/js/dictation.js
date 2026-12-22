// The small dictation window: session state, local history (copy, paste again, apply another
// template) and the account's templates. Talks to Tauri only through tauri.js.
import { invoke, listen } from "./tauri.js";
import { el, replace, $ } from "./dom.js";
import { applyStatic, onLocaleChange, setLocale, startLocale, t } from "./i18n.js";

let status = { phase: "idle", slot: null, hold: false, stage: null, template: null };
let templates = [];
let editing = null;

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
    rewriting: t("dictation.window.rewriting", { name: status.template ?? "" }),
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
  const text = entry.rewritten ?? entry.raw;
  const choose = el(
    "select",
    { class: "input", "aria-label": t("dictation.window.template"), dataset: { role: "apply" } },
    el("option", { value: "" }, t("dictation.window.template")),
    templates.map((template) => el("option", { value: template.id }, template.name)),
  );
  choose.addEventListener("change", async () => {
    if (!choose.value) return;
    await run("dictation_apply", { entry: entry.id, templateId: choose.value });
    await readHistory();
  });
  return el(
    "div",
    { class: "dictation-entry", dataset: { entry: String(entry.id) } },
    el("p", { class: "dictation-text" }, text),
    el("span", { class: "dictation-entry-sub" }, entry.template_name ?? t("dictation.window.raw")),
    el(
      "span",
      { class: "dictation-entry-actions" },
      el("button", { type: "button", class: "btn btn-secondary btn-sm", dataset: { role: "copy" },
        on: { click: () => run("dictation_copy", { text }) } }, t("dictation.window.copy")),
      el("button", { type: "button", class: "btn btn-secondary btn-sm", dataset: { role: "paste" },
        on: { click: () => run("dictation_paste", { text }) } }, t("dictation.window.paste")),
      templates.length ? choose : null,
    ),
  );
}

async function readHistory() {
  const entries = (await run("dictation_history")) ?? [];
  replace($("#dictation-history"), entries.map(entryRow));
  $("#dictation-empty").hidden = entries.length > 0;
}

function slotOptions(current) {
  const used = new Set(templates.filter((template) => template.shortcut && template.id !== editing?.id).map((template) => template.shortcut));
  const options = [el("option", { value: "" }, t("dictation.window.slotNone"))];
  for (let n = 2; n <= 9; n++) {
    options.push(el("option", { value: String(n), disabled: used.has(n) }, t("dictation.window.slotN", { n })));
  }
  const select = $("#template-slot");
  replace(select, options);
  select.value = current ? String(current) : "";
}

function openForm(template) {
  editing = template;
  $("#template-form").hidden = false;
  $("#template-name").value = template?.name ?? "";
  $("#template-instruction").value = template?.instruction ?? "";
  slotOptions(template?.shortcut ?? null);
}

function templateRow(template) {
  return el(
    "div",
    { class: "list-row", dataset: { template: template.id } },
    el("span", { class: "list-row-title" }, template.name),
    el("span", { class: "list-row-sub" }, template.shortcut ? t("dictation.window.slotN", { n: template.shortcut }) : t("dictation.window.slotNone")),
    el(
      "span",
      { class: "list-row-actions" },
      el("button", { type: "button", class: "btn btn-secondary btn-sm", dataset: { role: "edit" },
        on: { click: () => openForm(template) } }, t("settings.change")),
      el("button", { type: "button", class: "btn btn-ghost btn-sm", dataset: { role: "delete" },
        on: { click: async () => { await run("dictation_delete_template", { id: template.id }); await readTemplates(); } } },
      t("dictation.window.delete")),
    ),
  );
}

async function readTemplates() {
  templates = (await run("dictation_templates")) ?? [];
  replace($("#dictation-templates"), templates.map(templateRow));
  $("#templates-empty").hidden = templates.length > 0;
  $("#template-form").hidden = true;
  editing = null;
  await readHistory();
}

$("#dictation-close").addEventListener("click", () => run("dictation_close_window"));
$("#dictation-cancel").addEventListener("click", () => run("dictation_cancel"));
$("#dictation-clear").addEventListener("click", async () => {
  await run("dictation_clear_history");
  await readHistory();
});
$("#template-new").addEventListener("click", () => openForm(null));
$("#template-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const slot = $("#template-slot").value;
  const saved = await run("dictation_save_template", {
    id: editing?.id ?? null,
    name: $("#template-name").value.trim(),
    instruction: $("#template-instruction").value.trim(),
    shortcut: slot ? Number(slot) : null,
  });
  if (saved) await readTemplates();
});
window.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  if (status.phase !== "idle") run("dictation_cancel");
  else run("dictation_close_window");
});

onLocaleChange(() => {
  drawState();
  readTemplates();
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
await readTemplates();
