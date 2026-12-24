// Settings · General, "Updates": asks the app for a check and shows the state it publishes, with
// an answer for every outcome. The check itself lives in `updater.rs`.
import { $ } from "../dom.js";
import { version } from "../tauri.js";
import { t } from "../i18n.js";

/** States in which the app is working and another request would only follow it. */
const RUNNING = new Set(["checking", "downloading", "installing"]);

/** What the box shows for an `update_status` state; `null` while nothing was asked. */
export function describe(update) {
  const params = { version: update.version };
  const say = (tone, key, detail) => ({
    tone,
    title: t(`updates.${key}.title`, params),
    text: detail ?? t(`updates.${key}.text`, params),
  });
  switch (update.state) {
    case "checking":
    case "downloading":
    case "installing":
      return say("", update.state);
    case "current":
      return say("alert-success", "current");
    case "available":
      return say("", "available", update.notes || undefined);
    case "waiting":
      return say("alert-warning", "waiting", t(`updates.busy.${update.busy}`));
    case "installed":
      return say(
        "alert-success",
        "installed",
        update.busy ? t("updates.installed.later") : undefined,
      );
    case "refused":
      return say("alert-warning", "refused");
    case "failed": {
      const reason = t(`updates.failed.${update.reason}`);
      return say("alert-error", "failed", update.detail ? `${reason} (${update.detail})` : reason);
    }
    default:
      return null;
  }
}

/** Wire up the section; `enter(check)` reads the current state and, if asked, starts a check. */
export function wire(section, app) {
  const check = $("#update-check", section);
  const install = $("#update-install", section);
  const box = $("#update-result", section);
  let update = { state: "idle" };
  let installed = null;
  /** Events received, to tell an answer that an event has already overtaken. */
  let published = 0;

  function draw() {
    if (installed != null) $("#update-version", section).textContent = t("help.version", { version: installed });
    const shown = describe(update);
    box.hidden = !shown;
    check.disabled = RUNNING.has(update.state);
    install.hidden = update.state !== "available" && update.state !== "refused";
    if (!shown) return;
    box.className = `alert ${shown.tone}`;
    $("#update-title", box).textContent = shown.title;
    $("#update-text", box).textContent = shown.text;
  }

  function show(next) {
    update = next;
    draw();
  }

  async function request(command) {
    const before = published;
    try {
      const answer = await app.invoke(command);
      // A quick failure can be published before the command's own answer arrives.
      if (published === before) show(answer);
    } catch (failure) {
      show({ state: "failed", reason: "app", detail: String(failure) });
    }
  }

  check.addEventListener("click", () => request("check_update"));
  install.addEventListener("click", () => request("install_update"));
  app.listen("update-changed", ({ payload }) => {
    published += 1;
    show(payload);
  });
  app.onLocaleChange(draw);
  version().then((number) => {
    installed = number;
    draw();
  });

  return { enter: (asked) => request(asked ? "check_update" : "update_status") };
}
