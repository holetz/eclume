export interface SyntheticCaption {
  /** The recognizer grows or corrects the caption in place. */
  becomes(text: string): void
  remove(): void
}

/**
 * A page that behaves like the site's, with invented people. The behaviour suite and the browser suite
 * drive it, so a new site is proved by writing one of these.
 */
export interface SyntheticPage {
  /** Enters a call from the join screen, without a reload. Captions are off unless asked for. */
  join(title: string, options?: { captions?: boolean }): void
  leave(): void
  /** The page's own control that leaves the call. */
  leaveControl(): Element
  /** The controls of the call vanish for a moment while the site draws them again. */
  loseControls(): void
  findControls(): void
  rename(title: string): void
  /** The person uses the site's own control. */
  setCaptions(on: boolean): void
  captionsOn(): boolean
  say(name: string, text: string): SyntheticCaption
  /** The site draws the caption list again: same words, other elements. */
  redraw(): void
  /** The person goes to another part of the site while the call goes on, and the tab's title follows. */
  lookElsewhere(title: string): void
  lookBack(): void
}
