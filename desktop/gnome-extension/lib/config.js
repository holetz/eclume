// The dictation binding, read from the app's config.json. Only `dictation.enabled` and
// `dictation.shortcuts` are looked at; nothing else in the file is used. Pure.
import { parseCombo, toAccelerator } from "./accel.js";

/** The app's one dictation shortcut (`DictationAction::Raw`) and its default combination. */
const ID = "dictate-raw";
const DEFAULT_COMBO = "Ctrl+Alt+1";

/** The directory of the app's config, as Tauri's `app_config_dir` resolves it on Linux. */
export function configPath(env) {
  const base = env.XDG_CONFIG_HOME || `${env.HOME}/.config`;
  return `${base}/io.github.holetz.eclume/config.json`;
}

/**
 * `{ enabled, bindings }` from the text of config.json. A missing, empty or unreadable file is
 * the default with dictation on, as in the app; an invalid combination is left out rather than
 * replaced, so a typo never takes a different key than the person wrote. The other ids an older
 * app wrote (templates, the window) are ignored.
 */
export function parseBindings(text) {
  let dictation = {};
  try {
    const parsed = JSON.parse(text);
    if (parsed && typeof parsed.dictation === "object" && parsed.dictation !== null) {
      dictation = parsed.dictation;
    }
  } catch {
    // defaults
  }
  const enabled = dictation.enabled !== false;
  const changed = dictation.shortcuts?.[ID];
  const combo = typeof changed === "string" ? changed.trim() : DEFAULT_COMBO;
  const accelerator = toAccelerator(combo);
  const bindings = enabled && accelerator ? [{ id: ID, combo: parseCombo(combo), accelerator }] : [];
  return { enabled, bindings };
}

/** The command line arguments the app's single-instance hand-off takes for the key going down and up. */
export const START_ARGUMENTS = ["--dictate-start"];
export const STOP_ARGUMENTS = ["--dictate-stop"];
export const CANCEL_ARGUMENTS = ["--dictate-cancel"];
