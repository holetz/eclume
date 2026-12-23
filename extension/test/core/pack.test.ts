import { expect, test } from 'vitest'
import type { Turn } from '../../src/core/model.ts'
import { LIMITS, PART_BYTES, pack, repack } from '../../src/core/pack.ts'

const DAY = LIMITS.callMs
const turn = (seq: number, over: Partial<Turn> = {}): Turn => ({ seq, name: 'Alex Example', text: `Sentence ${seq}.`, startAt: seq * 1000, endAt: seq * 1000 + 500, ...over })
const size = (part: unknown) => new TextEncoder().encode(JSON.stringify({ turns: part })).length

test('offsets count from the start, in order', () => {
  const [track, ...rest] = pack({ startedAt: 1_000, endedAt: 9_000 }, [turn(3), turn(2)])
  expect(rest).toEqual([])
  expect(track).toMatchObject({ startedAt: 1_000, endedAt: 9_000 })
  expect(track?.parts).toEqual([[{ name: 'Alex Example', start_ms: 1000, end_ms: 1500, text: 'Sentence 2.' }, { name: 'Alex Example', start_ms: 2000, end_ms: 2500, text: 'Sentence 3.' }]])
})

test('no turns: a track with its limits and no parts', () => {
  expect(pack({ startedAt: 0, endedAt: 5 }, [])).toEqual([{ startedAt: 0, endedAt: 5, parts: [] }])
})

test('1,000 turns fill a part and one more opens the next', () => {
  const parts = pack({ startedAt: 0, endedAt: 1 }, Array.from({ length: 1001 }, (_, i) => turn(i)))[0]?.parts
  expect(parts?.map((p) => p.length)).toEqual([1000, 1])
})

test('20,000 turns fill a track and nothing of the rest is lost', () => {
  const tracks = pack({ startedAt: 0, endedAt: 20_500_000 }, Array.from({ length: 20_500 }, (_, i) => turn(i)))
  expect(tracks.map((t) => t.parts.flat().length)).toEqual([20_000, 500])
  expect(tracks[1]).toMatchObject({ startedAt: 20_000_000, endedAt: 20_500_000 })
  expect(tracks[1]?.parts[0]?.[0]).toMatchObject({ start_ms: 0, text: 'Sentence 20000.' })
})

test('no part passes the bytes of a request, whatever the script', () => {
  const turns = Array.from({ length: 600 }, (_, i) => turn(i, { text: '会'.repeat(2000) }))
  const parts = pack({ startedAt: 0, endedAt: 1 }, turns)[0]?.parts ?? []
  expect(parts.length).toBeGreaterThan(1)
  for (const part of parts) expect(size(part)).toBeLessThanOrEqual(PART_BYTES)
  expect(parts.flat()).toHaveLength(600)
})

test('200 parts fill a track', () => {
  const turns = Array.from({ length: 450 }, (_, i) => turn(i, { text: 'x'.repeat(1500) }))
  const tracks = pack({ startedAt: 0, endedAt: 1 }, turns, 3200)
  expect(Math.max(...tracks.map((t) => t.parts.length))).toBe(200)
  expect(tracks.flatMap((t) => t.parts.flat())).toHaveLength(450)
})

test('24 hours fill a track, and offsets stay inside it', () => {
  const tracks = pack({ startedAt: 0, endedAt: DAY + 90_000 }, [turn(1), turn(2, { startAt: DAY - 100, endAt: DAY + 100 }), turn(3, { startAt: DAY + 60_000, endAt: DAY + 61_000 })])
  expect(tracks.map((t) => t.parts.flat().length)).toEqual([1, 2])
  for (const t of tracks) {
    expect(t.endedAt - t.startedAt).toBeLessThanOrEqual(DAY)
    for (const w of t.parts.flat()) expect(w.end_ms).toBeLessThanOrEqual(DAY)
  }
  expect(pack({ startedAt: 0, endedAt: 3 * DAY }, [turn(1)])[0]?.endedAt).toBe(DAY)
})

test('a long text becomes consecutive turns with all its characters; a long name is cut', () => {
  const text = '😀'.repeat(4500)
  const wires = pack({ startedAt: 0, endedAt: 1 }, [turn(1, { text, name: '名'.repeat(300), startAt: 0, endAt: 9000 })])[0]?.parts.flat() ?? []
  expect(wires.map((w) => [Array.from(w.text).length, w.start_ms, w.end_ms])).toEqual([[2000, 0, 3000], [2000, 3000, 6000], [500, 6000, 9000]])
  expect(wires.map((w) => w.text).join('')).toBe(text)
  expect(Array.from(wires[0]?.name ?? '')).toHaveLength(200)
})

test('a clock that went back never gives a negative offset', () => {
  const [track] = pack({ startedAt: 10_000, endedAt: 5_000 }, [turn(1, { startAt: 8_000, endAt: 7_000 })])
  expect(track?.parts.flat()).toMatchObject([{ start_ms: 0, end_ms: 0 }])
  expect(track?.endedAt).toBe(10_000)
})

test('repack gives null when the turns no longer fit in one track', () => {
  const wires = Array.from({ length: 201 }, () => ({ name: 'a', start_ms: 0, end_ms: 0, text: 'x'.repeat(1000) }))
  expect(repack(wires, 1100)).toBeNull()
  expect(repack(wires, 2300)?.flat()).toHaveLength(201)
})
