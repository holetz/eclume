import { strToU8, zipSync } from 'fflate'
import { expect, test } from 'vitest'
import { raise } from '../scripts/pack.ts'

const zip = (version: string, worker = 'one', name = 'eclume') => zipSync({ 'manifest.json': strToU8(JSON.stringify({ name, version })), 'worker.js': strToU8(worker) })

test('a changed package gets a version the browsers take as an update', () => {
  expect(raise(zip('0.1.0'), zip('0.1.0'))).toBeNull()
  expect(raise(zip('0.1.9', 'two'), zip('0.1.9'))).toBe('0.1.10')
  expect(raise(zip('0.1.0', 'one', 'other'), zip('0.1.0'))).toBe('0.1.1')
  // Raised by hand, or by an earlier packing.
  expect(raise(zip('0.2.0', 'two'), zip('0.1.9'))).toBeNull()
  expect(raise(zip('0.1.10', 'two'), zip('0.1.9'))).toBeNull()
  // A merge that brought an older number back.
  expect(raise(zip('0.1.3', 'two'), zip('0.2.4'))).toBe('0.2.5')
  expect(raise(zip('0.1.3'), zip('0.2.4'))).toBe('0.2.5')
})
