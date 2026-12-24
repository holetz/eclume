// Settings · Integrations: the programs eclume connects to, as `integrations` returns them. Each
// integration is one row with its lines (state, note, the line's own actions) and the one action
// that turns it on or off. Titles, descriptions, states and notes come from the catalogs, by id, so
// a new integration needs no change here. The states are the app's: the window adds none.
import { $, el, replace } from "../dom.js";
import { t } from "../i18n.js";

const POLL_MS = 3000;
const TONES = {
  installed: "badge-success",
  restart: "badge-warning",
  approval: "badge-warning",
  not_installed: "badge-warning",
  duplicated: "badge-warning",
  failed: "badge-danger",
};

/** Wire up the panel: `enter()` reads and keeps reading while open; `leave()` stops. */
export function wire(section, app) {
  const list = $("#integrations", section);
  const message = $("#integrations-message", section);
  let items = [];
  let drawn = "";
  let timer = null;
  /** The integration asking for confirmation. */
  let confirming = null;
  /** The integration whose action is running. */
  let busy = null;
  /** The folder shown by "Show folder". */
  let folder = null;
  /** Each change of an integration makes older readings stale. */
  let generation = 0;

  function say(failure) {
    message.hidden = !failure;
    message.textContent = failure ? String(failure) : "";
  }

  function button(key, label, name, onClick, variant = "btn-secondary") {
    return el(
      "button",
      {
        type: "button",
        class: `btn ${variant} btn-sm`,
        dataset: { key },
        "aria-label": name ? `${label}: ${name}` : null,
        disabled: busy !== null,
        on: { click: onClick },
      },
      label,
    );
  }

  async function change(id, enabled) {
    generation += 1;
    busy = id;
    confirming = null;
    say(null);
    draw();
    try {
      items = await app.invoke("set_integration", { id, enabled });
    } catch (failure) {
      say(failure);
    }
    busy = null;
    draw(`${id}:primary`);
  }

  async function run(command) {
    say(null);
    try {
      return await app.invoke(command);
    } catch (failure) {
      say(failure);
      return null;
    }
  }

  function lineRow(item, line) {
    const name = line.name ?? "";
    const about = name || t(`integrations.${item.id}.title`);
    const actions = [];
    if (line.connect) {
      actions.push(
        button(`${item.id}:connect:${line.id}`, t("integrations.connect"), about, () => run("open_extension_page")),
      );
    }
    if (line.folder) {
      actions.push(
        button(`${item.id}:folder:${line.id}`, t("integrations.folder"), about, async () => {
          folder = (await run("browser_extension_folder")) ?? folder;
          draw();
        }),
      );
    }
    return el(
      "li",
      { class: "integration-line", dataset: { line: line.id, state: line.state } },
      el(
        "div",
        { class: "integration-state" },
        name ? el("span", { class: "integration-name" }, name) : null,
        el("span", { class: `badge ${TONES[line.state] ?? ""}` }, t(`integrations.state.${line.state}`)),
        line.version ? el("span", { class: "text-muted tiny" }, t("integrations.version", { version: line.version })) : null,
      ),
      line.note ? el("span", { class: "small" }, t(`integrations.note.${line.note}`, { page: line.page })) : null,
      line.reason ? el("span", { class: "small integration-reason" }, line.reason) : null,
      actions.length ? el("div", { class: "row integration-actions" }, actions) : null,
    );
  }

  function confirmation(item) {
    const cancel = () => {
      confirming = null;
      draw(`${item.id}:primary`);
    };
    return el(
      "div",
      {
        class: "alert alert-warning integration-confirm",
        role: "alertdialog",
        "aria-labelledby": `confirm-${item.id}-title`,
        "aria-describedby": `confirm-${item.id}-text`,
        on: {
          keydown: (event) => {
            // Escape answers the question; it does not leave the settings.
            if (event.key !== "Escape") return;
            event.preventDefault();
            event.stopPropagation();
            cancel();
          },
        },
      },
      el("span", { class: "alert-title", id: `confirm-${item.id}-title` }, t(`integrations.${item.id}.confirmTitle`)),
      el("span", { id: `confirm-${item.id}-text` }, t(`integrations.${item.id}.confirmText`)),
      el(
        "div",
        { class: "row integration-actions" },
        button(`${item.id}:keep`, t("integrations.keep"), null, cancel),
        button(`${item.id}:confirm`, t("integrations.turnOffConfirm"), null, () => change(item.id, false), "btn-primary"),
      ),
    );
  }

  function primary(item) {
    if (!item.action) return null;
    const title = t(`integrations.${item.id}.title`);
    const act = () => {
      if (item.action !== "turn_off") return change(item.id, true);
      if (!item.confirm) return change(item.id, false);
      confirming = item.id;
      draw(`${item.id}:keep`);
    };
    const label = busy === item.id ? t("integrations.working") : t(`integrations.action.${item.action}`);
    return el("div", { class: "row integration-actions" }, button(`${item.id}:primary`, label, title, act));
  }

  /** Redraw, keeping the focus where it was, or moving it to `focus`. */
  function draw(focus) {
    const active = document.activeElement;
    const key = focus ?? (list.contains(active) ? active.dataset.key : null);
    drawn = JSON.stringify(items);
    replace(
      list,
      items.map((item) =>
        el(
          "li",
          { class: "integration", dataset: { integration: item.id } },
          el("h5", { class: "list-row-title flush" }, t(`integrations.${item.id}.title`)),
          el("span", { class: "text-muted small" }, t(`integrations.${item.id}.description`)),
          el("ul", { class: "integration-lines" }, item.lines.map((line) => lineRow(item, line))),
          item.id === "browser_extension" && folder ? el("code", { class: "code-block integration-folder" }, folder) : null,
          confirming === item.id ? confirmation(item) : primary(item),
        ),
      ),
    );
    if (key) list.querySelector(`[data-key="${CSS.escape(key)}"]`)?.focus();
  }

  async function read() {
    const asked = generation;
    try {
      const answer = await app.invoke("integrations");
      // A reading that started before a change says what was there, not what is.
      if (asked !== generation || busy !== null) return;
      items = answer;
    } catch (failure) {
      say(failure);
      return;
    }
    // Redraw only what changed: a redraw moves what a screen reader is reading.
    if (JSON.stringify(items) !== drawn) draw();
  }

  function leave() {
    clearInterval(timer);
    timer = null;
    confirming = null;
  }

  app.onLocaleChange(() => draw());

  return {
    enter() {
      if (timer) return;
      say(null);
      drawn = "";
      read();
      timer = setInterval(() => {
        if (!document.hidden) read();
      }, POLL_MS);
    },
    leave,
  };
}
