import type { CaptionEntry, Turn } from './model.ts'
import { clean, continues } from './text.ts'

interface Known {
  node: object | null
  name: string
  text: string
  /** Null for a caption that was on the page but is not part of the track. */
  turn: Turn | null
  /** Taken from a stored turn: `text` is all of it, and what the page showed of it last is not known. */
  stored?: boolean
}

const REMEMBERED = 300
// A caption that appears with words already in it was being said before: about 16 characters a second.
const MS_PER_CHARACTER = 60
const MAX_LEAD_MS = 15_000
// The first words are often replaced whole while they are recognized.
const UNSETTLED_MS = 3_000
const UNSETTLED_CHARACTERS = 12
// For a caption that rolls. A correction changes far less than this.
const DROPPED_CHARACTERS = 100
const ANCHOR_CHARACTERS = 16
const CORRECTED_CHARACTERS = 24

/**
 * The turn of a caption that rolls: `whole` is the turn so far, `shown` what the page showed of it last,
 * or null when that is not known, and `next` what it shows now. Where the text alone cannot tell what was
 * dropped, what is stored is kept and `next` follows it.
 */
function rolled(whole: string, shown: string | null, next: string): string {
  if (next.startsWith(whole)) return next
  if (next.length < ANCHOR_CHARACTERS) {
    if (whole.endsWith(next)) return whole
  } else {
    const head = next.slice(0, ANCHOR_CHARACTERS)
    for (let at = whole.indexOf(head); at >= 0; at = whole.indexOf(head, at + 1)) {
      let same = head.length
      while (same < next.length && whole[at + same] === next[same]) same += 1
      // `next` goes on from there to the end of the turn, but for a few last words recognized anew.
      if (whole.length - at - same <= CORRECTED_CHARACTERS) return whole.slice(0, at) + next
    }
  }
  // A caption this short had dropped nothing: it grew long enough for that, or this is a correction.
  if (shown === null) return whole.length < DROPPED_CHARACTERS ? next : `${whole} ${next}`
  if (next.length < shown.length - DROPPED_CHARACTERS) return `${whole} ${next}`
  return whole.slice(0, whole.length - shown.length) + next
}

/** Turns the captions visible on the page, read again and again, into turns: one per utterance. */
export class TurnTracker {
  private known: Known[] = []
  private readonly firstSeen = new WeakMap<object, number>()
  private nextSeq: number
  private floor: number
  /** Something was said while nothing was read, and may still be on the page. */
  private gap: boolean

  /** `recent` are the last turns already stored, when another script was reading this same call before. */
  constructor(nextSeq: number, floor: number, recent: Turn[] = [], gap = false) {
    this.gap = gap
    this.nextSeq = nextSeq
    this.floor = floor
    this.known = recent.map((turn) => ({ node: null, name: turn.name, text: turn.text, turn, stored: true }))
  }

  /**
   * Reading starts again at `floor`. What was on the page before is not part of the track; a caption first
   * seen after it is left to the next `read`.
   */
  skip(entries: CaptionEntry[], floor: number): void {
    this.floor = floor
    this.known = entries
      .filter((e) => (this.firstSeen.get(e.node) ?? -Infinity) < floor)
      .map((e) => ({ node: e.node, name: clean(e.name), text: clean(e.text), turn: null }))
  }

  /** The turns that are new or changed since the last read. */
  read(raw: CaptionEntry[], now: number): Turn[] {
    const entries: CaptionEntry[] = []
    for (const e of raw) {
      const entry = { node: e.node, name: clean(e.name), text: clean(e.text), rolls: e.rolls ?? false }
      if (!entry.text) continue
      if (!this.firstSeen.has(entry.node)) this.firstSeen.set(entry.node, now)
      // A caption can be drawn before its name; it is taken when the name arrives.
      if (entry.name) entries.push(entry)
    }
    if (entries.length === 0) return []
    if (this.reused(entries)) for (const k of this.known) k.node = null

    const byNode = new Map(this.known.flatMap((k) => (k.node ? [[k.node, k] as const] : [])))
    let first = entries.findIndex((e) => byNode.has(e.node))
    if (first < 0) {
      const seen = this.align(entries)
      // Not one caption known, and some of them may have been said while it was off: none is taken.
      if (this.gap && seen.last < 0) seen.last = entries.length - 1
      this.gap = false
      for (let i = 0; i <= seen.last; i += 1) {
        const entry = entries[i] as CaptionEntry
        const known = seen.pairs.get(i) ?? this.ignore(entry)
        known.node = entry.node
        byNode.set(entry.node, known)
      }
      first = 0
    }

    const changed: Turn[] = []
    entries.forEach((entry, i) => {
      const known = byNode.get(entry.node)
      if (known && known.name === entry.name && known.text === entry.text) return
      if (known && this.same(known, entry, now)) {
        const shown = known.stored ? null : known.text
        known.name = entry.name
        known.text = entry.text
        known.stored = false
        if (!known.turn) return
        const text = entry.rolls ? rolled(known.turn.text, shown, entry.text) : entry.text
        known.turn = { ...known.turn, text, endAt: Math.max(known.turn.endAt, now) }
        changed.push(known.turn)
        return
      }
      if (known) known.node = null
      // Older captions, back on the page because the person scrolled up.
      if (!known && i < first) return void (this.ignore(entry).node = entry.node)
      changed.push(this.add(entry, now, known !== undefined))
    })
    if (this.known.length > REMEMBERED) this.known.splice(0, this.known.length - REMEMBERED)
    return changed
  }

  private ignore(entry: CaptionEntry): Known {
    const known: Known = { node: entry.node, name: entry.name, text: entry.text, turn: null }
    this.known.unshift(known)
    return known
  }

  private add(entry: CaptionEntry, now: number, again: boolean): Turn {
    const seen = again ? now : (this.firstSeen.get(entry.node) ?? now)
    const lead = Math.min(entry.text.length * MS_PER_CHARACTER, MAX_LEAD_MS)
    const turn = { seq: this.nextSeq, name: entry.name, text: entry.text, startAt: Math.min(Math.max(this.floor, seen - lead), now), endAt: now }
    this.nextSeq += 1
    this.known.push({ node: entry.node, name: entry.name, text: entry.text, turn })
    return turn
  }

  private same(known: Known, entry: CaptionEntry, now: number): boolean {
    // Left out before its name was on the page: the name arriving does not make it a new one.
    if (!known.turn && !known.name) return continues(known.text, entry.text)
    if (known.name !== entry.name) return false
    if (continues(known.text, entry.text)) return true
    const age = known.turn ? now - known.turn.endAt : Infinity
    return known.text.length <= UNSETTLED_CHARACTERS && age <= UNSETTLED_MS
  }

  /** The page moved its texts to other elements: the elements say nothing, only the texts do. */
  private reused(entries: CaptionEntry[]): boolean {
    const byNode = new Map(entries.map((e) => [e.node, e]))
    return this.known.some((k) => {
      const entry = k.node && byNode.get(k.node)
      if (!entry || (entry.name === k.name && continues(k.text, entry.text))) return false
      return entries.some((e) => e !== entry && e.name === k.name && e.text === k.text)
    })
  }

  /** The list was drawn again: find the newest known caption in it. What comes after it is new. */
  private align(entries: CaptionEntry[]): { last: number; pairs: Map<number, Known> } {
    const last = this.known.length - 1
    for (let anchor = last; anchor >= Math.max(0, last - 50); anchor -= 1) {
      let best = { count: 0, at: -1 }
      for (let at = 0; at < entries.length; at += 1) {
        let count = 0
        while (this.matches(anchor - count, entries[at - count], count === 0 && anchor === last)) count += 1
        if (count > best.count) best = { count, at }
      }
      // One caption alone is enough only where the list has to begin with it; an old "Yes." proves nothing.
      if (best.count >= 2 || (best.count === 1 && anchor === last && (best.at === 0 || anchor === 0 || this.gap))) {
        const pairs = new Map<number, Known>()
        for (let i = 0; i < best.count; i += 1) pairs.set(best.at - i, this.known[anchor - i] as Known)
        return { last: best.at, pairs }
      }
    }
    return { last: -1, pairs: new Map() }
  }

  private matches(index: number, entry: CaptionEntry | undefined, growing: boolean): boolean {
    const known = this.known[index]
    if (!known || !entry || known.name !== entry.name) return false
    // Another script stored the whole turn: what the page shows of it may be only its end.
    if (entry.rolls && known.stored && entry.text.length >= ANCHOR_CHARACTERS && known.text.endsWith(entry.text)) return true
    return known.text === entry.text || (growing && continues(known.text, entry.text))
  }
}
