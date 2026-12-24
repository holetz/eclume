import { expect, test, vi } from 'vitest'
import { parseAddress } from '../../src/core/address.ts'
import { call } from '../../src/core/api.ts'

const request = { origin: 'https://eclume.example.com', path: '/me', method: 'GET' as const, token: 'eclp_x' }

test('the token goes to the configured address only: no redirect, cookie, referrer or cache', async () => {
  const fetcher = vi.fn(async () => new Response('{}'))
  await call(fetcher, request, 0)
  expect(fetcher).toHaveBeenCalledWith('https://eclume.example.com/api/v1/me', expect.objectContaining({ redirect: 'manual', credentials: 'omit', referrerPolicy: 'no-referrer', cache: 'no-store' }))
})

test('a redirect is an answer of its own and is not followed', async () => {
  expect(await call(async () => new Response(null, { status: 302, headers: { Location: 'https://example.com' } }), request, 0)).toEqual({ kind: 'redirect' })
  expect(await call(async () => ({ type: 'opaqueredirect', status: 0 }) as Response, request, 0)).toEqual({ kind: 'redirect' })
})

test('Retry-After in seconds and as a date', async () => {
  const answer = (value: string) => call(async () => new Response('{"code":"rate_limited"}', { status: 429, headers: { 'Retry-After': value } }), request, Date.UTC(2026, 0, 1))
  expect(await answer('90')).toMatchObject({ code: 'rate_limited', retryAfterMs: 90_000 })
  expect(await answer('Thu, 01 Jan 2026 00:02:00 GMT')).toMatchObject({ retryAfterMs: 120_000 })
  expect(await answer('soon')).toMatchObject({ retryAfterMs: null })
})

test.each([
  ['eclume.example.com', { origin: 'https://eclume.example.com', code: null }],
  [' https://192.0.2.10:8443/library ', { origin: 'https://192.0.2.10:8443', code: null }],
  ['https://eclume.example.com/parear?codigo=K7Q4MX&ca=ab', { origin: 'https://eclume.example.com', code: 'K7Q4MX' }],
  ['http://localhost:8000', { origin: 'http://localhost:8000', code: null }],
  ['http://eclume.example.com', { error: 'insecure' }],
  ['ftp://eclume.example.com', { error: 'address' }],
  ['https://user:pass@eclume.example.com', { error: 'address' }],
  ['https://*', { error: 'address' }],
  ['*', { error: 'address' }],
  ['', { error: 'address' }],
  ['not an address', { error: 'address' }],
])('address %s', (input, expected) => {
  expect(parseAddress(input)).toEqual(expected)
})
