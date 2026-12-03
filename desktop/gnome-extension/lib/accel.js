// Key combinations as the app writes them in config.json ("Ctrl+Alt+1") and as the Shell wants
// them ("<Control><Alt>1"). Pure: no GNOME imports, so the tests run it in Node.

const MODIFIERS = {
  ctrl: { name: "ctrl", accel: "<Control>" },
  control: { name: "ctrl", accel: "<Control>" },
  alt: { name: "alt", accel: "<Alt>" },
  option: { name: "alt", accel: "<Alt>" },
  shift: { name: "shift", accel: "<Shift>" },
  super: { name: "super", accel: "<Super>" },
  cmd: { name: "super", accel: "<Super>" },
  command: { name: "super", accel: "<Super>" },
  meta: { name: "super", accel: "<Super>" },
};

/** `Ctrl+Alt+1` becomes `{ modifiers: ["ctrl", "alt"], key: "1" }`; a combination with no
 * modifier, no key or two keys is `null`: an unmodified key would be taken from every app. */
export function parseCombo(text) {
  if (typeof text !== "string") return null;
  const modifiers = [];
  let key = null;
  for (const raw of text.split("+")) {
    const part = raw.trim();
    if (!part) return null;
    const modifier = MODIFIERS[part.toLowerCase()];
    if (modifier) {
      if (!modifiers.includes(modifier.name)) modifiers.push(modifier.name);
    } else if (key === null) {
      key = part.length === 1 ? part.toLowerCase() : part;
    } else {
      return null;
    }
  }
  if (key === null || modifiers.length === 0) return null;
  return { modifiers, key };
}

/** The accelerator string `Main.wm.addKeybinding` takes, or `null` for an invalid combination. */
export function toAccelerator(text) {
  const combo = parseCombo(text);
  if (!combo) return null;
  const accel = combo.modifiers
    .map((name) => Object.values(MODIFIERS).find((m) => m.name === name).accel)
    .join("");
  return accel + combo.key;
}
