// What the core works with. No site and no browser API here: a site adapter fills `CaptionEntry`, the
// background worker stores the rest.

/** One caption on the page. `node` is the element that holds it: the same element is the same caption. */
export interface CaptionEntry {
  node: object
  name: string
  text: string
  /** The page may drop the oldest words of a caption it goes on growing, or empty it and go on. */
  rolls?: boolean
}

/** Who said what, in epoch milliseconds. `seq` is chosen by the page script and never reused in a call. */
export interface Turn {
  seq: number
  name: string
  text: string
  startAt: number
  endAt: number
}

/** What the page shows about the captions, for the icon and the popup. */
export type Reading = 'reading' | 'captions-off' | 'no-captions' | 'no-names'

/** A call being read, or held because a person turned it off, until the page leaves it. */
export interface Call {
  id: string
  site: string
  platform: string
  /** The connection the call was read for: server and account. */
  key: string
  tabId: number
  documentId: string
  /** When the page saw it begin, or null when reading started in the middle of it. */
  joined: number | null
  title: string | null
  startedAt: number
  /** Last moment of the call that was read. */
  seenAt: number
  /** Last sign of life of the page, reading or not. */
  aliveAt: number
  /** The person turned this call off. */
  off: boolean
  /** When the person chose it, or 0: a choice that arrives late does not undo a newer one. */
  chosenAt: number
  /** Whether it is being read now; false also when the site, the permission or the connection went away. */
  capturing: boolean
  pausedAt: number
  /** Grows each time reading starts again, so what the page said in between is never taken. */
  epoch: number
  /** Nothing said before this is part of the current epoch. */
  floorAt: number
  /** Captions were turned on once, or seen on: they are never turned on again in this call. */
  captionsHandled: boolean
  reading: Reading
  /**
   * The page said nothing for a long time, as when the computer sleeps. What was read already went to its
   * track; what a person chose for this call waits here for the page.
   */
  asleep: boolean
}

export type Problem = 'network' | 'busy' | 'rejected' | 'track_limit' | 'too_large' | 'refused' | 'closed' | 'permission'

/** A finished call on its way to the server. */
export interface Track {
  /** Local id. */
  id: string
  /** The call it was read from: one call can become several tracks. */
  call: string
  /** Id at the server: a new one is used when the server holds other content under the old one. */
  uuid: string
  key: string
  platform: string
  title: string | null
  startedAt: number
  endedAt: number
  parts: number
  turns: number
  /** Something of it was sent, so deleting it also asks the server. */
  started: boolean
  opened: boolean
  /** Parts the server confirmed. */
  confirmed: number
  partBytes: number
  attempts: number
  nextAt: number
  problem: Problem | null
  /** It will not be tried again until a person asks. */
  stopped: boolean
  deleting: boolean
}

export interface WireTurn {
  name: string
  start_ms: number
  end_ms: number
  text: string
}

export interface Part {
  track: string
  number: number
  turns: WireTurn[]
}

export interface Connection {
  /** `<origin>|<account id>`. */
  key: string
  origin: string
  server: string
  account: string
  token: string
  /** The server refused the token: nothing is sent until the person connects again. */
  rejected: boolean
}

export interface SiteSettings {
  enabled: boolean
  /** The person allowed the extension to turn captions on when a call starts. */
  captions: boolean
}

export interface Outcome {
  id: string
  call: string
  platform: string
  /** Id at the server, or null when nothing was sent. */
  uuid: string | null
  key: string
  title: string | null
  endedAt: number
  result: 'sent' | 'sent-without-captions' | 'nothing-read'
}
