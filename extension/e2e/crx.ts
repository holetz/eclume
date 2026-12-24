import { type KeyObject, createHash, createPublicKey, sign } from 'node:crypto'

const varint = (n: number): number[] => (n < 128 ? [n] : [(n % 128) + 128, ...varint(Math.floor(n / 128))])
const field = (number: number, data: Buffer) => Buffer.concat([Buffer.from([...varint(number * 8 + 2), ...varint(data.length)]), data])
const u32 = (n: number) => {
  const bytes = Buffer.alloc(4)
  bytes.writeUInt32LE(n)
  return bytes
}

/** A package signed as the desktop app signs it (`desktop/src-tauri/src/crx.rs`), and the id its key gives. */
export function crx(zip: Uint8Array, key: KeyObject): { id: string; file: Buffer } {
  const publicKey = createPublicKey(key).export({ type: 'spki', format: 'der' })
  const hash = createHash('sha256').update(publicKey).digest().subarray(0, 16)
  const signed = field(1, hash)
  const signature = sign('sha256', Buffer.concat([Buffer.from('CRX3 SignedData\0'), u32(signed.length), signed, zip]), key)
  const header = Buffer.concat([field(3, Buffer.concat([field(1, publicKey), field(2, signature)])), field(10_000, signed)])
  const id = [...hash.toString('hex')].map((digit) => String.fromCharCode(97 + Number.parseInt(digit, 16))).join('')
  return { id, file: Buffer.concat([Buffer.from('Cr24'), u32(3), u32(header.length), header, zip]) }
}
