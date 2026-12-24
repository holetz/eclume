import type { CaptionEntry } from '../core/model.ts'

/** The `platform` values of the contract. A new site needs its value there first. */
export type Platform = 'teams' | 'meet'

/** The captions as the page shows them now. */
export interface Captions {
  /** The caption box is on the page, with or without anything in it. */
  on: boolean
  /** Every caption visible, oldest first. A caption whose name cannot be read has an empty `name`. */
  entries: CaptionEntry[]
}

/**
 * What the extension needs to know about one meeting site. Every method only reads the page, except
 * `turnCaptionsOn`. An adapter is asked again at each change of the page and keeps no state, except for
 * what a page takes away that the core needs: docs/standards/code/browser-extension.md §Google Meet.
 */
export interface Adapter {
  /** The person is in the call: not on the join screen, not in the lobby, not after leaving. */
  inCall(doc: Document): boolean
  /**
   * The page shows for certain that the person is outside a call, as on the join screen: whatever call there
   * was is over. Without it a call ends only after its controls are gone for a while.
   */
  outside(doc: Document): boolean
  /** The meeting's title, or null while the page does not show it for certain. */
  title(doc: Document): string | null
  captions(doc: Document): Captions
  /** Uses the page's own control. `wanted` turns false when the person changed their mind meanwhile. */
  turnCaptionsOn(doc: Document, wanted: () => boolean): Promise<void>
}

export interface Site {
  /** Stable: it is the key of the person's choices for the site. */
  id: string
  /** Product name, shown as it is in every language. */
  name: string
  platform: Platform
  /** Where the page script runs, as match patterns of exact hosts. */
  origins: string[]
  adapter: Adapter
}
