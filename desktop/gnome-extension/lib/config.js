// The dictation bindings, read from the app's config.json. Only `dictation.enabled` and
// `dictation.shortcuts` are looked at; nothing else in the file is used. Pure.
import { parseCombo, toAccelerator } from "./accel.js";

/** The binding ids of the app (`DictationAction::id`): raw text, template slots 2 to 9, window. */
export const ACTIONS = [
  { id: "dictate-raw", slot: 1 },
  ...[2, 3, 4, 5, 6, 7, 8, 9].map((slot) => ({ id: `dictate-${slot}`, slot })),
  { id: "dictate-window", slot: null },
];

/** The combination an action has when the person did not change it. */
export function defaultCombo(action) {
  return `Ctrl+Alt+${action.slot ?? 0}`;
}

/** The directory of the app's config, as Tauri's `app_config_dir` resolves it on Linux. */
export function configPath(env) {
  const base = env.XDG_CONFIG_HOME || `${env.HOME}/.config`;
  return `${base}/io.github.holetz.eclume/config.json`;
}

/**
 * `{ enabled, bindings }` from the text of config.json. A missing, empty or unreadable file is
 * every default with dictation on, as in the app; an invalid combination is left out rather than
 * replaced, so a typo never takes a different key than the person wrote.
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
  const overrides =
    dictation.shortcuts && typeof dictation.shortcuts === "object" ? dictation.shortcuts : {};
  const bindings = [];
  const taken = new Set();
  for (const action of ACTIONS) {
    const combo = typeof overrides[action.id] === "string" ? overrides[action.id].trim() : defaultCombo(action);
    const accelerator = toAccelerator(combo);
    if (!accelerator || taken.has(accelerator)) continue;
    taken.add(accelerator);
    bindings.push({ ...action, combo: parseCombo(combo), accelerator });
  }
  return { enabled, bindings: enabled ? bindings : [] };
}

/** The command line arguments the app's single-instance hand-off takes for a key going down. */
export function pressArguments(binding) {
  return binding.slot === null ? ["--dictate-window"] : ["--dictate-start", String(binding.slot)];
}

export const STOP_ARGUMENTS = ["--dictate-stop"];
export const CANCEL_ARGUMENTS = ["--dictate-cancel"];
