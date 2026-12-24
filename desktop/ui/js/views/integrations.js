// Settings · Integrations: the programs eclume connects to, as `integrations` returns them. Each
// integration is one block: its title with the one action that turns it on or off, and its lines
// (state, note, the line's own actions). Titles, descriptions, states and notes come from the
// catalogs, by id, so a new integration needs no change here. The states are the app's: the window
// adds none.
import { $, el, replace } from "../dom.js";
import { t } from "../i18n.js";

const POLL_MS = 3000;
/** How long an action that just swapped stays deaf, so a second click does not act on the new one. */
const SETTLE_MS = 600;
const TONES = {
  installed: "badge-success",
  restart: "badge-warning",
  approval: "badge-warning",
  not_installed: "badge-warning",
  disabled_in_browser: "badge-warning",
  disabled_in_gnome: "badge-warning",
  duplicated: "badge-warning",
  failed: "badge-danger",
};

/** Wire up the panel: `enter()` reads and keeps reading while open; `leave()` stops. */
export function wire(section, app) {
  const list = $("#integrations", section);
  const message = $("#integrations-message", section);
  const loading = $("#integrations-loading", section);
  const announcer = $("#integrations-announcer", section);
  let items = [];
  let drawn = "";
  let timer = null;
  /** The integration asking for confirmation. */
  let confirming = null;
  /** The integrations whose change is running, and those that just finished one. */
  const busy = new Set();
  const settling = new Set();
  /** The folder shown by "Show folder". */
  let folder = null;
  let readFailure = null;
  let actionFailure = null;
  /** A change or a new visit makes what was asked before stale. */
  let generation = 0;
  /** The generation of the reading under way, if any: one at a time. */
  let reading = null;

  function showMessage() {
    const failure = actionFailure ?? readFailure;
    message.hidden = !failure;
    message.textContent = failure ? String(failure) : "";
  }

  function settle(id) {
    settling.add(id);
    setTimeout(() => {
      settling.delete(id);
      draw();
    }, SETTLE_MS);
  }

  /** A button that keeps the focus while it waits: `aria-disabled`, not `disabled`. */
  function button(key, label, name, onClick, { variant = "btn-secondary", waiting = false } = {}) {
    return el(
      "button",
      {
        type: "button",
        class: `btn ${variant} btn-sm`,
        dataset: { key },
        "aria-label": name ? `${label}: ${name}` : null,
        "aria-disabled": waiting ? "true" : null,
        on: {
          click: () => {
            if (!waiting) onClick();
          },
          // A held key repeats; one press is one action.
          keydown: (event) => {
            if (event.repeat && (event.key === "Enter" || event.key === " ")) event.preventDefault();
          },
        },
      },
      label,
    );
  }

  /** Take what the app says now, and tell a screen reader what changed state. */
  function accept(next) {
    const before = new Map(items.flatMap((item) => item.lines.map((line) => [`${item.id}/${line.id}`, line.state])));
    const changes = next.flatMap((item) =>
      item.lines
        .filter((line) => before.size && before.get(`${item.id}/${line.id}`) !== line.state)
        .map((line) => {
          const title = t(`integrations.${item.id}.title`);
          const about = line.name ? `${title}, ${line.name}` : title;
          return `${about}: ${t(`integrations.state.${line.state}`)}`;
        }),
    );
    items = next;
    if (changes.length) announcer.textContent = changes.join(". ");
  }

  async function change(id, enabled) {
    if (busy.has(id)) return;
    generation += 1;
    const asked = generation;
    busy.add(id);
    confirming = null;
    actionFailure = null;
    showMessage();
    draw(`${id}:primary`);
    let answer = null;
    try {
      answer = await app.invoke("set_integration", { id, enabled });
    } catch (failure) {
      actionFailure = failure;
    }
    // Left and reopened in between: this answer is of another visit.
    if (!busy.delete(id)) return;
    if (answer) {
      // Only the one changed: another may have changed since this was asked.
      const found = answer.find((item) => item.id === id);
      accept(items.map((item) => (item.id === id && found ? found : item)));
    }
    showMessage();
    settle(id);
    draw();
    if (asked === generation) read();
  }

  async function run(command) {
    actionFailure = null;
    showMessage();
    try {
      return await app.invoke(command);
    } catch (failure) {
      actionFailure = failure;
      showMessage();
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
    const waiting = settling.has(item.id);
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
        button(`${item.id}:confirm`, t("integrations.turnOffConfirm"), null, () => change(item.id, false), {
          variant: "btn-primary",
          waiting,
        }),
      ),
    );
  }

  function primary(item) {
    if (!item.action || confirming === item.id) return null;
    const act = () => {
      if (item.action !== "turn_off") return change(item.id, true);
      if (!item.confirm) return change(item.id, false);
      confirming = item.id;
      settle(item.id);
      draw(`${item.id}:keep`);
    };
    const working = busy.has(item.id);
    const label = working ? t("integrations.working") : t(`integrations.action.${item.action}`);
    return button(`${item.id}:primary`, label, t(`integrations.${item.id}.title`), act, {
      waiting: working || settling.has(item.id),
    });
  }

  function block(item) {
    return el(
      "li",
      { class: "integration", dataset: { integration: item.id } },
      el(
        "div",
        { class: "integration-head" },
        el("h5", { class: "list-row-title flush" }, t(`integrations.${item.id}.title`)),
        primary(item),
      ),
      el("span", { class: "text-muted small" }, t(`integrations.${item.id}.description`)),
      confirming === item.id ? confirmation(item) : null,
      el("ul", { class: "integration-lines" }, item.lines.map((line) => lineRow(item, line))),
      item.id === "browser_extension" && folder ? el("code", { class: "code-block integration-folder" }, folder) : null,
    );
  }

  /** Redraw, keeping the focus where it was, or moving it to `focus`. */
  function draw(focus) {
    const active = document.activeElement;
    const key = focus ?? (list.contains(active) ? active.dataset.key : null);
    drawn = JSON.stringify(items);
    loading.hidden = items.length > 0 || reading === null;
    replace(list, items.map(block));
    if (key) list.querySelector(`[data-key="${CSS.escape(key)}"]`)?.focus();
  }

  async function read() {
    if (reading === generation) return;
    const asked = generation;
    reading = asked;
    loading.hidden = items.length > 0;
    let answer = null;
    let failed = null;
    try {
      answer = await app.invoke("integrations");
    } catch (failure) {
      failed = failure;
    }
    if (reading === asked) reading = null;
    // A reading that started before a change says what was there, not what is.
    if (asked !== generation) return;
    readFailure = failed;
    showMessage();
    loading.hidden = true;
    if (!answer) return;
    // Those being changed stay as they were until their own answer.
    accept(answer.map((item) => (busy.has(item.id) ? (items.find((old) => old.id === item.id) ?? item) : item)));
    // Redraw only what changed: a redraw moves what a screen reader is reading.
    if (JSON.stringify(items) !== drawn) draw();
  }

  function leave() {
    clearInterval(timer);
    timer = null;
    confirming = null;
    busy.clear();
    generation += 1;
  }

  app.onLocaleChange(() => draw());

  return {
    enter() {
      if (timer) return;
      actionFailure = null;
      readFailure = null;
      showMessage();
      items = [];
      announcer.textContent = "";
      draw();
      read();
      timer = setInterval(() => {
        if (!document.hidden) read();
      }, POLL_MS);
    },
    leave,
  };
}
