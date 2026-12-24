import type { Turn, WireTurn } from './model.ts'
import { clip, pieces } from './text.ts'

/** The limits of contract 2.41.0, docs/standards/api/contrato-v1.md §Meeting track. */
export const LIMITS = {
  parts: 200,
  turnsPerPart: 1000,
  turns: 20_000,
  callMs: 24 * 3600 * 1000,
  name: 200,
  text: 2000,
  title: 300,
}
/** Half of the server's 1 MiB, so a proxy with a lower ceiling than the server's rarely matters. */
export const PART_BYTES = 512 * 1024
/** A part is not cut below this: a single turn at its limits fits. */
export const MIN_PART_BYTES = 16 * 1024

export interface Packed {
  startedAt: number
  endedAt: number
  parts: WireTurn[][]
}

const encoder = new TextEncoder()
const ENVELOPE = encoder.encode('{"turns":[]}').length

function bytes(turn: WireTurn): number {
  return encoder.encode(JSON.stringify(turn)).length + 1
}

/** Parts being filled, each within the limits of one request. */
class Parts {
  readonly list: WireTurn[][] = []
  private readonly partBytes: number
  private size = 0
  private count = 0

  constructor(partBytes: number) {
    this.partBytes = partBytes
  }

  /** False, and nothing added, when the track is at its limits. */
  add(turn: WireTurn): boolean {
    const cost = bytes(turn)
    const current = this.list.at(-1)
    const fits = current !== undefined && current.length < LIMITS.turnsPerPart && this.size + cost <= this.partBytes
    if (this.count >= LIMITS.turns || (!fits && this.list.length >= LIMITS.parts)) return false
    if (fits) {
      current.push(turn)
      this.size += cost
    } else {
      this.list.push([turn])
      this.size = ENVELOPE + cost
    }
    this.count += 1
    return true
  }
}

/** The same turns in parts of another size, or null when they no longer fit in one track. */
export function repack(turns: WireTurn[], partBytes: number): WireTurn[][] | null {
  const parts = new Parts(partBytes)
  return turns.every((turn) => parts.add(turn)) ? parts.list : null
}

/** A finished call as tracks: one, or consecutive ones when it is longer than a track may be. */
export function pack(call: { startedAt: number; endedAt: number }, turns: Turn[], partBytes = PART_BYTES): Packed[] {
  const open = (startedAt: number) => ({ startedAt, endAt: startedAt, parts: new Parts(partBytes) })
  let track = open(call.startedAt)
  const tracks = [track]
  for (const turn of [...turns].sort((a, b) => a.startAt - b.startAt || a.seq - b.seq)) {
    const texts = pieces(turn.text, LIMITS.text)
    const length = Math.min(LIMITS.callMs, Math.max(0, turn.endAt - turn.startAt))
    texts.forEach((text, i) => {
      const startAt = Math.max(call.startedAt, turn.startAt + Math.floor((length * i) / texts.length))
      const endAt = Math.max(startAt, turn.startAt + Math.floor((length * (i + 1)) / texts.length))
      const wire = (): WireTurn => ({
        name: clip(turn.name, LIMITS.name),
        start_ms: startAt - track.startedAt,
        end_ms: endAt - track.startedAt,
        text,
      })
      if (endAt - track.startedAt > LIMITS.callMs || !track.parts.add(wire())) {
        track = open(startAt)
        tracks.push(track)
        track.parts.add(wire())
      }
      track.endAt = Math.max(track.endAt, endAt)
    })
  }
  track.endAt = Math.min(Math.max(track.endAt, call.endedAt), track.startedAt + LIMITS.callMs)
  return tracks.map((t) => ({ startedAt: t.startedAt, endedAt: t.endAt, parts: t.parts.list }))
}
