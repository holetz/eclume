// The paste key the app asks for, as the key events the virtual keyboard emits. Pure.

const KEYS = {
  shift: 0xffe1, // Shift_L
  control: 0xffe3, // Control_L
  insert: 0xff63,
  v: 0x76,
};

const CHORDS = {
  "shift-insert": { modifiers: ["shift"], key: "insert" },
  "ctrl-v": { modifiers: ["control"], key: "v" },
  "ctrl-shift-v": { modifiers: ["control", "shift"], key: "v" },
};

/**
 * The key events for a paste key id, in order: modifiers down, the key down and up, modifiers up
 * in reverse. An id the app has no chord for (`none`, anything unknown) is `null`: nothing is sent.
 */
export function pasteEvents(id) {
  const chord = CHORDS[id];
  if (!chord) return null;
  const events = [];
  for (const name of chord.modifiers) events.push({ keyval: KEYS[name], pressed: true });
  events.push({ keyval: KEYS[chord.key], pressed: true });
  events.push({ keyval: KEYS[chord.key], pressed: false });
  for (const name of [...chord.modifiers].reverse()) events.push({ keyval: KEYS[name], pressed: false });
  return events;
}
