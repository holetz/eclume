// The muxers draw a random stream serial for every Ogg they write (Mediabunny with Math.random,
// libogg through ffmpeg), so the same file converted twice hashes differently and the import never
// finds it already in the library. The encoder is deterministic: only the serial and the page CRC
// (which covers it) differ. This rewrites both, so the SHA-256 depends on the audio alone.

const CAPTURE = [0x4f, 0x67, 0x67, 0x53] // "OggS"
const HEADER = 27
const SERIAL_AT = 14
const CRC_AT = 22
/** The serial every converted stream carries: the bytes "ECLU". */
const FIXED_SERIAL = 0x55_4c_43_45

const TABLE = (() => {
  const table = new Uint32Array(256)
  for (let i = 0; i < 256; i++) {
    let r = i << 24
    for (let bit = 0; bit < 8; bit++) r = r & 0x80_00_00_00 ? (r << 1) ^ 0x04_c1_1d_b7 : r << 1
    table[i] = r >>> 0
  }
  return table
})()

/** The Ogg page checksum: CRC-32 with polynomial 0x04c11db7, no reflection and no final xor. */
export function oggCrc(page: Uint8Array): number {
  let crc = 0
  for (const byte of page) crc = ((crc << 8) ^ TABLE[((crc >>> 24) ^ byte) & 0xff]) >>> 0
  return crc
}

/** Lengths of the whole pages, or `null` when the bytes are not an Ogg made only of whole pages. */
function pageSizes(bytes: Uint8Array): number[] | null {
  const sizes: number[] = []
  for (let at = 0; at < bytes.length; ) {
    if (at + HEADER > bytes.length || CAPTURE.some((b, i) => bytes[at + i] !== b)) return null
    const segments = bytes[at + HEADER - 1]
    let size = HEADER + segments
    if (at + size > bytes.length) return null
    for (let i = 0; i < segments; i++) size += bytes[at + HEADER + i]
    if (at + size > bytes.length) return null
    sizes.push(size)
    at += size
  }
  return sizes.length > 0 ? sizes : null
}

/**
 * Copy of the Ogg with every stream's serial replaced by a fixed one (distinct streams of a chained
 * file stay distinct) and every page CRC recomputed. Bytes that are not whole Ogg pages come back
 * as they were: the hash of what the engine wrote is better than a guess.
 */
export function normalizeOggSerial(bytes: Uint8Array<ArrayBuffer>): Uint8Array<ArrayBuffer> {
  const sizes = pageSizes(bytes)
  if (!sizes) return bytes
  const out = bytes.slice()
  const view = new DataView(out.buffer, out.byteOffset, out.byteLength)
  const serials = new Map<number, number>()
  let at = 0
  for (const size of sizes) {
    const original = view.getUint32(at + SERIAL_AT, true)
    if (!serials.has(original)) serials.set(original, (FIXED_SERIAL + serials.size) >>> 0)
    view.setUint32(at + SERIAL_AT, serials.get(original)!, true)
    view.setUint32(at + CRC_AT, 0, true)
    view.setUint32(at + CRC_AT, oggCrc(out.subarray(at, at + size)), true)
    at += size
  }
  return out
}
