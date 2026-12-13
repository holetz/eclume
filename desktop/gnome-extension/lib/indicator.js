// The dictation indicator's placement and focus decisions. The Shell acts; this module decides, so
// the geometry and the "who gets the focus back" rule are proved in Node. The app's indicator
// window (Tauri label `dictation-indicator`) is recognised by its title alone: that is the contract.

/** The indicator window's title, fixed with the app (epic holetz/eclume#630 Design). */
export const INDICATOR_TITLE = "eclume · ditado · indicador";

/** Space between the top bar (the work area's top edge) and the indicator, in logical pixels. */
export const INDICATOR_GAP = 8;

/** Is `title` the indicator window's? Exact match: `eclume · ditado` is the dictation window. */
export function isIndicatorTitle(title) {
  return title === INDICATOR_TITLE;
}

/**
 * Where the indicator's frame goes: horizontally centred in the work area, `INDICATOR_GAP` below
 * the top bar (the work area already starts under it, where the clock is).
 * `area` and `frame` are `{x, y, width, height}`; the result is `{x, y}` in whole pixels.
 */
export function indicatorPosition(area, frame) {
  return {
    x: Math.round(area.x + (area.width - frame.width) / 2),
    y: Math.round(area.y + INDICATOR_GAP),
  };
}

/**
 * Remembers the last focused window that is not the indicator and decides when the focus goes back
 * to it. Windows are opaque; `isIndicator(window)` and `isAlive(window)` read them.
 */
export class FocusMemory {
  #last = null;
  #isIndicator;
  #isAlive;

  constructor(isIndicator, isAlive) {
    this.#isIndicator = isIndicator;
    this.#isAlive = isAlive;
  }

  /** The window the focus would go back to, or `null`. */
  get last() {
    return this.#last;
  }

  /**
   * The focused window changed (`null` when none has it). Another window is remembered; the
   * indicator taking the focus returns the window to give it back to, or `null` when there is
   * none or it is gone.
   */
  focusChanged(window) {
    if (!window) return null;
    if (!this.#isIndicator(window)) {
      this.#last = window;
      return null;
    }
    return this.restore();
  }

  /** The window to give the focus back to now (after the hold's grab ends), or `null`. */
  restore() {
    if (!this.#last) return null;
    if (this.#isIndicator(this.#last) || !this.#isAlive(this.#last)) {
      this.#last = null;
      return null;
    }
    return this.#last;
  }
}
