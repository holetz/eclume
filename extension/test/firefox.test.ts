import { expect, test, vi } from 'vitest'
import { adapt, withoutPort } from '../src/firefox/permissions.ts'

test('a server on a port is asked for by its host', () => {
  expect(withoutPort('https://eclume.example.com:8443/*')).toBe('https://eclume.example.com/*')
  expect(withoutPort('http://127.0.0.1:5173/*')).toBe('http://127.0.0.1/*')
  expect(withoutPort('https://[::1]:8443/*')).toBe('https://[::1]/*')
  expect(withoutPort('https://meet.google.com/*')).toBe('https://meet.google.com/*')
})

test('giving back one port of a host keeps the server connected on another', async () => {
  const remove = vi.fn<(asked: unknown) => Promise<boolean>>(async () => true)
  const permissions = { contains: vi.fn(async () => true), request: vi.fn(async () => true), remove }
  let used: string | undefined = 'https://host.example.com:9000'
  adapt(permissions as never, async () => used)

  await permissions.remove({ origins: ['https://host.example.com/*'] } as never)
  await permissions.remove({ origins: ['https://host.example.com:8443/*'] } as never)
  expect(remove).not.toHaveBeenCalled()
  await permissions.remove({ origins: ['https://other.example.com:8443/*'] } as never)
  used = undefined
  await permissions.remove({ origins: ['https://host.example.com:9000/*'] } as never)
  expect(remove.mock.calls).toEqual([[{ origins: ['https://other.example.com/*'] }], [{ origins: ['https://host.example.com/*'] }]])
})
