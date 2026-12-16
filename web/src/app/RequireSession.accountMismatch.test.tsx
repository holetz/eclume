// A tab that another account has outdated sends the account it was loaded for; the server refuses with
// `account_mismatch`, and the page runs #742's account change: nothing of the old account stays, the new account's
// content loads, and the refused request is not sent again (#748).
import { act, screen } from '@testing-library/react'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { api, StaleSessionError } from '../api/client'
import { fixtures } from '../test/fixtures'
import { mockFetch, problem } from '../test/http'
import { preloadRoute, renderApp } from '../test/render'

beforeAll(() => preloadRoute('/'))

afterEach(() => {
  vi.unstubAllGlobals()
  window.sessionStorage.clear()
})

const other = { ...fixtures.me(), user: { ...fixtures.me().user, id: 'outra-conta', name: 'Beatriz Souza' } }
const A_TITLE = 'Planejamento semanal'
const B_TITLE = 'Reunião da conta B'
const LIBRARY = '/?visao=semana&data=2026-09-21'

/** A server for two accounts that shares one cookie: `session` is whose cookie it is now. */
function server() {
  const state = { session: 'a' as 'a' | 'b' }
  const mine = () => (state.session === 'a' ? fixtures.me() : other)
  /** The route as the real server runs it: a header for another account than the session's is refused first. */
  const guarded =
    (answer: () => unknown) =>
    (request: Request) =>
      request.headers.get('X-Account-Id') !== null && request.headers.get('X-Account-Id') !== mine().user.id
        ? problem('account_mismatch', 403)
        : answer()
  const http = mockFetch({
    'GET /api/v1/me': () => mine(),
    'GET /api/v1/recordings': guarded(() => {
      const page = fixtures.recordingWeekPage()
      return state.session === 'a' ? page : { ...page, items: [{ ...page.items[0]!, title: B_TITLE }] }
    }),
    'GET /api/v1/tags': guarded(() => fixtures.tagList()),
    'GET /api/v1/collections': guarded(() => fixtures.collectionPage()),
    'GET /api/v1/fields': guarded(() => fixtures.fieldPage()),
    'GET /api/v1/people': guarded(() => fixtures.personPage()),
    'PATCH /api/v1/recordings/:id': guarded(() => fixtures.recordingTranscribed()),
  })
  return { state, http }
}

describe('a request of a page whose account is no longer the session\'s', () => {
  it('is refused, the page changes account with its notice, and the request is not sent again', async () => {
    const { state, http } = server()
    renderApp(LIBRARY)
    expect(await screen.findAllByText(A_TITLE)).not.toHaveLength(0)
    expect(http.requests('GET /api/v1/recordings')[0]!.headers.get('X-Account-Id')).toBe(fixtures.me().user.id)

    // Another tab signs in as B: the cookie is B's, this page still holds A.
    state.session = 'b'
    const refused = api.PATCH('/api/v1/recordings/{recording_id}', {
        params: { path: { recording_id: fixtures.recordingTranscribed().id } },
        body: { title: 'texto da conta A' },
      })
    await expect(refused).rejects.toBeInstanceOf(StaleSessionError)

    expect(await screen.findAllByText(B_TITLE)).not.toHaveLength(0)
    expect(screen.queryByText(A_TITLE)).not.toBeInTheDocument()
    expect(screen.getByRole('status', { name: /conta/i })).toHaveTextContent(/outra conta/i)
    // Nothing was resent, and what the new account asks for carries its own id.
    expect(http.requests('PATCH /api/v1/recordings/:id')).toHaveLength(1)
    const after = http.requests('GET /api/v1/recordings').at(-1)!
    expect(after.headers.get('X-Account-Id')).toBe(other.user.id)
  })

  it('a refusal for another reason leaves the page and the account alone', async () => {
    const { http } = server()
    renderApp(LIBRARY)
    expect(await screen.findAllByText(A_TITLE)).not.toHaveLength(0)
    const reads = http.requests('GET /api/v1/me').length
    http.fetch.mockImplementationOnce(async () => problem('forbidden', 403))
    await act(() => api.GET('/api/v1/tags'))
    expect(http.requests('GET /api/v1/me')).toHaveLength(reads)
    expect(screen.getAllByText(A_TITLE)).not.toHaveLength(0)
    expect(screen.queryByRole('status', { name: /conta/i })).not.toBeInTheDocument()
  })
})
