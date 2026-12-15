// @vitest-environment node
import { describe, expect, it } from 'vitest'
import { createConverter, type Engines } from './convert'
import { normalizeOggSerial, oggCrc } from './ogg-serial'

/** One Ogg page with the given serial and a valid CRC, the way a muxer writes it. */
function page(serial: number, sequence: number, body: number[], flags = 0): Uint8Array<ArrayBuffer> {
  const bytes = new Uint8Array(27 + 1 + body.length)
  const view = new DataView(bytes.buffer)
  bytes.set([0x4f, 0x67, 0x67, 0x53], 0)
  view.setUint8(5, flags)
  view.setUint32(14, serial, true)
  view.setUint32(18, sequence, true)
  view.setUint8(26, 1)
  view.setUint8(27, body.length)
  bytes.set(body, 28)
  view.setUint32(22, oggCrc(bytes), true)
  return bytes
}

function stream(serial: number): Uint8Array<ArrayBuffer> {
  const parts = [page(serial, 0, [1, 2, 3], 2), page(serial, 1, [4, 5, 6, 7]), page(serial, 2, [8], 4)]
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0))
  let at = 0
  for (const p of parts) {
    out.set(p, at)
    at += p.length
  }
  return out
}

function pages(bytes: Uint8Array<ArrayBuffer>) {
  const found: { serial: number; stored: number; computed: number }[] = []
  for (let at = 0; at < bytes.length; ) {
    const view = new DataView(bytes.buffer, bytes.byteOffset + at)
    const size = 27 + view.getUint8(26) + view.getUint8(27)
    const copy = bytes.slice(at, at + size)
    const stored = view.getUint32(22, true)
    new DataView(copy.buffer).setUint32(22, 0, true)
    found.push({ serial: view.getUint32(14, true), stored, computed: oggCrc(copy) })
    at += size
  }
  return found
}

describe('normalizeOggSerial', () => {
  it('gives the same bytes to streams that differ only in the serial', () => {
    const a = normalizeOggSerial(stream(681_713_011))
    const b = normalizeOggSerial(stream(248_579_657))
    expect(a).toEqual(b)
  })

  it('keeps every page CRC valid and the serial equal across pages', () => {
    const out = pages(normalizeOggSerial(stream(3_000_000_000)))
    expect(out).toHaveLength(3)
    expect(new Set(out.map((p) => p.serial)).size).toBe(1)
    for (const p of out) expect(p.stored).toBe(p.computed)
  })

  it('leaves everything but the serial and the CRC untouched', () => {
    const before = stream(7)
    const after = normalizeOggSerial(before)
    expect(after).toHaveLength(before.length)
    let at = 0
    for (const p of pages(before)) {
      const size = 27 + 1 + (before[at + 27] ?? 0)
      for (let i = at; i < at + size; i++) {
        const rel = i - at
        const header = (rel >= 14 && rel < 18) || (rel >= 22 && rel < 26)
        if (!header) expect(after[i]).toBe(before[i])
      }
      at += size
      expect(p.serial).toBe(7)
    }
    expect(pages(after).map((p) => p.stored)).toEqual(pages(after).map((p) => p.computed))
  })

  it('returns anything that is not a whole Ogg stream as it came', () => {
    const text = new TextEncoder().encode('OggS…')
    expect(normalizeOggSerial(text)).toBe(text)
    const cut = stream(9).slice(0, 40)
    expect(normalizeOggSerial(cut)).toBe(cut)
  })
})

describe('convertAudio hash', () => {
  const scope = {
    isSecureContext: true,
    AudioDecoder: function AudioDecoder() {},
    AudioEncoder: function AudioEncoder() {},
    crypto: globalThis.crypto,
  }
  const input = new Blob([new Uint8Array(1000)])

  for (const engine of ['webcodecs', 'ffmpeg'] as const) {
    it(`gives the same sha256 for the same file twice through ${engine}`, async () => {
      let serial = 1_000
      const run = async () => new Blob([stream((serial += 99_991))], { type: 'audio/ogg; codecs=opus' })
      const engines: Engines = {
        webcodecs: run,
        ffmpeg: run,
        probe: async () => ({ durationSec: 1, hasAudio: true, decodable: true }),
        measureDuration: async () => 1,
      }
      const { convertAudio } = createConverter(engines, scope)
      const first = await convertAudio(input, { engine })
      const second = await convertAudio(input, { engine })
      expect(second.sha256).toBe(first.sha256)
      expect(await second.blob.arrayBuffer()).toEqual(await first.blob.arrayBuffer())
    })
  }
})
