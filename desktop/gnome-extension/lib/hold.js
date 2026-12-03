// Hold-to-talk as a state machine over the events the Shell reports while a dictation binding is
// down. It decides; the extension acts. Pure, so the grab that follows a hold can be proved to
// end on every path: release of the key, release of a modifier, Esc, the watchdog, or a new press.

/** A hold never outlives the app's own cap (100 s) by more than this. */
export const WATCHDOG_MS = 105_000;

const MODIFIER_KEYS = {
  ctrl: ["control_l", "control_r"],
  alt: ["alt_l", "alt_r", "meta_l", "meta_r"],
  shift: ["shift_l", "shift_r"],
  super: ["super_l", "super_r"],
};

export class HoldTracker {
  #hold = null;

  get holding() {
    return this.#hold !== null;
  }

  /** The hold in progress, or `null`. */
  get binding() {
    return this.#hold?.binding ?? null;
  }

  /**
   * A dictation binding went down. The window binding is a one-shot; a second press while a hold
   * is open is ignored (key repeat, or another binding).
   */
  press(binding, now) {
    if (binding.slot === null) return [{ type: "window" }];
    if (this.#hold) return [];
    this.#hold = { binding, since: now };
    return [{ type: "start", binding }];
  }

  /** A key came up on the stage (`name` is the Clutter key name, e.g. `1`, `Control_L`). */
  keyRelease(name) {
    if (!this.#hold) return [];
    const released = String(name).toLowerCase();
    const { combo } = this.#hold.binding;
    const modifier = combo.modifiers.some((mod) => MODIFIER_KEYS[mod].includes(released));
    return released === combo.key.toLowerCase() || modifier ? this.#end("stop") : [];
  }

  /** A key went down while the hold has the keyboard: Esc cancels, the rest is swallowed. */
  keyPress(name) {
    if (!this.#hold) return [];
    return String(name) === "Escape" ? this.#end("cancel") : [];
  }

  /** The modifier mask polled while held; a modifier the binding needs being up ends the hold. */
  modifiers(down) {
    if (!this.#hold) return [];
    const missing = this.#hold.binding.combo.modifiers.some((mod) => !down[mod]);
    return missing ? this.#end("stop") : [];
  }

  /** Time passing: the watchdog. */
  tick(now) {
    if (!this.#hold || now - this.#hold.since < WATCHDOG_MS) return [];
    return this.#end("stop");
  }

  /** The extension is going away or the grab was lost: the hold is over, and the clip stops. */
  abort() {
    return this.#hold ? this.#end("stop") : [];
  }

  #end(type) {
    this.#hold = null;
    return [{ type }];
  }
}
