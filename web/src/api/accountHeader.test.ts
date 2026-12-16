// @vitest-environment node
// The page says which account it was loaded for on every user request, from one place: the API client (#748).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fixtures } from '../test/fixtures'
import { empty, json, mockFetch, problem } from '../test/http'

const HEADER = 'X-Account-Id'
const A = '01928f3a-1c00-7a00-8000-0000000000aa'

// The page's account is module state: every test starts from a page that does not know its account yet.
async function load() {
  vi.resetModules()
  return import('./client')
}

beforeEach(() => vi.resetModules())
afterEach(() => vi.unstubAllGlobals())

describe('X-Account-Id', () => {
  it('is not sent before the page knows its account, and not on `GET /me`, which is how it learns it', async () => {
    const { createApiClient, setPageAccount } = await load()
    const http = mockFetch({ 'GET /api/v1/me': () => fixtures.me(), 'GET /api/v1/tags': () => fixtures.tagList() })
    const api = createApiClient('http://localhost')
    await api.GET('/api/v1/tags')
    expect(http.requests('GET /api/v1/tags')[0].headers.get(HEADER)).toBeNull()
    setPageAccount(A)
    await api.GET('/api/v1/me')
    expect(http.requests('GET /api/v1/me')[0].headers.get(HEADER)).toBeNull()
  })

  it('goes on reads and writes of the user, and not on the admin panel', async () => {
    const { createApiClient, setPageAccount } = await load()
    const http = mockFetch({
      'GET /api/v1/tags': () => fixtures.tagList(),
      'DELETE /api/v1/tokens/:id': () => empty(),
      'GET /api/v1/admin/me': () => ({}),
    })
    setPageAccount(A)
    const api = createApiClient('http://localhost')
    await api.GET('/api/v1/tags')
    await api.DELETE('/api/v1/tokens/{token_id}', { params: { path: { token_id: 't1' } } })
    await api.GET('/api/v1/admin/me')
    expect(http.requests('GET /api/v1/tags')[0].headers.get(HEADER)).toBe(A)
    expect(http.requests('DELETE /api/v1/tokens/:id')[0].headers.get(HEADER)).toBe(A)
    expect(http.requests('GET /api/v1/admin/me')[0].headers.get(HEADER)).toBeNull()
  })

  it('the account is the one the page was set to, until it is set again', async () => {
    const { createApiClient, setPageAccount } = await load()
    const http = mockFetch({ 'GET /api/v1/tags': () => fixtures.tagList() })
    const api = createApiClient('http://localhost')
    setPageAccount(A)
    await api.GET('/api/v1/tags')
    setPageAccount('outra')
    await api.GET('/api/v1/tags')
    expect(http.requests('GET /api/v1/tags').map((r) => r.headers.get(HEADER))).toEqual([A, 'outra'])
  })

  it('the upload calls carry it (create, part URLs, complete) and the signed part URL does not', async () => {
    const { createApiClient, setPageAccount } = await load()
    const { runUpload } = await import('../upload/multipart')
    const upload = {
      ...fixtures.uploadCreated(),
      size_bytes: 10,
      part_size: 4,
      part_count: 3,
      parts: [1].map((n) => ({
        part_number: n,
        method: 'PUT' as const,
        url: `http://127.0.0.1:4010/api/v1/uploads/x/parts/${n}`,
        headers: {},
        expires_at: '2099-01-01T00:00:00Z',
      })),
    }
    const more = [2, 3].map((n) => ({ ...upload.parts[0]!, part_number: n, url: upload.parts[0]!.url.replace(/\d$/, String(n)) }))
    const http = mockFetch({
      'POST /api/v1/uploads': () => json(upload, 201),
      'POST /api/v1/uploads/:id/part-urls': () => ({ parts: more }),
      'PUT /api/v1/uploads/:id/parts/:n': () => empty(200, { ETag: '"e"' }),
      'POST /api/v1/uploads/:id/complete': () => json(fixtures.recordingQueued(), 201),
    })
    setPageAccount(A)
    await runUpload(
      {
        blob: new Blob(['0123456789']),
        sha256: 'e8a08c6af61744061af021cbb0b9acdf8c408b203cd2f3e2ac455e72e067aee5',
        filename: 'reuniao.ogg',
        contentType: 'audio/ogg',
        title: 'x',
        durationMs: 1,
      },
      { client: createApiClient('http://localhost'), retryDelayMs: () => 0 },
    )
    for (const key of ['POST /api/v1/uploads', 'POST /api/v1/uploads/:id/part-urls', 'POST /api/v1/uploads/:id/complete']) {
      expect(http.requests(key)[0]?.headers.get(HEADER), key).toBe(A)
    }
    const parts = http.requests('PUT /api/v1/uploads/:id/parts/:n')
    expect(parts).toHaveLength(3)
    expect(parts.every((request) => request.headers.get(HEADER) === null)).toBe(true)
  })
})

describe('a refusal for another account', () => {
  it('reaches the listeners once, is not sent again, and leaves other 403s alone', async () => {
    const { createApiClient, onAccountMismatch, setPageAccount, StaleSessionError } = await load()
    const http = mockFetch({
      'PATCH /api/v1/recordings/:id': () => problem('account_mismatch', 403),
      'GET /api/v1/tags': () => problem('forbidden', 403),
    })
    const listener = vi.fn()
    onAccountMismatch(listener)
    setPageAccount(A)
    const api = createApiClient('http://localhost')
    // The answer is the one of a session that is ending, never an error of the page.
    await expect(
      api.PATCH('/api/v1/recordings/{recording_id}', { params: { path: { recording_id: 'r1' } }, body: { title: 'x' } }),
    ).rejects.toBeInstanceOf(StaleSessionError)
    expect(listener).toHaveBeenCalledTimes(1)
    expect(http.requests('PATCH /api/v1/recordings/:id')).toHaveLength(1)
    expect((await api.GET('/api/v1/tags')).response.status).toBe(403)
    expect(listener).toHaveBeenCalledTimes(1)
  })
})
