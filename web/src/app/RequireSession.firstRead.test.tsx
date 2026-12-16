// Back on a tab that another account has outdated (#748): the first read of the next screen carries the page's
// account and is refused, so the new account's content never shows under the previous account's name; the refusal is
// not an error of the page and is not read again; and a screen shown from a fresh cache, which makes no request, is
// brought up to date when the tab comes back, by reading `/me` again.
import { act, screen } from '@testing-library/react'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { fixtures } from '../test/fixtures'
import { mockFetch, problem } from '../test/http'
import { preloadRoute, renderApp } from '../test/render'

beforeAll(() => preloadRoute('/', '/pessoas', '/tags', '/agente'))

afterEach(() => {
  vi.unstubAllGlobals()
  window.sessionStorage.clear()
})

const other = { ...fixtures.me(), user: { ...fixtures.me().user, id: 'outra-conta', name: 'Beatriz Souza' } }
const A_NAME = fixtures.me().user.name
const A_TITLE = 'Planejamento semanal'
const MARK = 'Marca da conta B'
const LIBRARY = '/?visao=semana&data=2026-09-21'

/** One cookie shared by two accounts; every route refuses a header for another account than the session's. */
function server() {
  const state = { session: 'a' as 'a' | 'b' }
  const mine = () => (state.session === 'a' ? fixtures.me() : other)
  const b = () => state.session === 'b'
  const guarded = (answer: () => unknown) => (request: Request) => {
    const claimed = request.headers.get('X-Account-Id')
    return claimed !== null && claimed !== mine().user.id ? problem('account_mismatch', 403) : answer()
  }
  const http = mockFetch({
    'GET /api/v1/me': () => mine(),
    'GET /api/v1/recordings': guarded(() => {
      const page = fixtures.recordingWeekPage()
      return b() ? { ...page, items: [{ ...page.items[0]!, title: MARK }] } : page
    }),
    'GET /api/v1/tags': guarded(() => {
      const tags = fixtures.tagList()
      return b() ? { ...tags, items: [{ ...tags.items[0]!, name: MARK }] } : tags
    }),
    'GET /api/v1/me/tag-assignment': guarded(() => ({ auto_fill: true, instructions: '', mode: 'fixed', new_limit: 1, catalog_count: 2, catalog_limit: 200 })),
    'GET /api/v1/collections': guarded(() => fixtures.collectionPage()),
    'GET /api/v1/fields': guarded(() => fixtures.fieldPage()),
    'GET /api/v1/people': guarded(() => {
      const people = fixtures.personPage()
      return b() ? { ...people, items: [{ ...people.items[0]!, name: MARK }] } : people
    }),
    'GET /api/v1/agent/sessions': guarded(() => ({
      items: [{ ...fixtures.agentSession(), title: b() ? MARK : 'Conversa A' }],
      next_cursor: null,
    })),
    'GET /api/v1/people/facets': guarded(() => ({ companies: [], departments: [], tags: [] })),
    'GET /api/v1/me/voice-assignment': guarded(() => fixtures.voiceAssignment()),
    'GET /api/v1/agent/skills': guarded(() => ({ items: [] })),
  })
  return { state, http }
}

/** Records every moment the new account's content is on screen while the previous account's name still is. */
function watchForLeak() {
  const leaks: string[] = []
  const check = () => {
    const text = document.body.textContent ?? ''
    if (text.includes(MARK) && text.includes(A_NAME)) leaks.push(text)
  }
  const observer = new MutationObserver(check)
  observer.observe(document.body, { subtree: true, childList: true, characterData: true })
  return { leaks, stop: () => observer.disconnect() }
}

describe('the first read of a screen opened from a tab that another account has outdated', () => {
  it.each([
    ['Pessoas', '/pessoas', 'people'],
    ['Agente', '/agente', 'agent/sessions'],
    ['Tags', '/tags', 'tags'],
  ])('%s: it is refused, the change notice shows, and the new account\'s content never sits under the old name', async (_name, path, resource) => {
    const { state, http } = server()
    const { client, router } = renderApp(LIBRARY)
    expect(await screen.findAllByText(A_TITLE)).not.toHaveLength(0)
    expect(document.body.textContent).toContain(A_NAME)
    const watch = watchForLeak()

    state.session = 'b'
    await act(() => router.navigate(path))

    expect(await screen.findAllByText(MARK)).not.toHaveLength(0)
    expect(screen.getByRole('status', { name: /conta/i })).toHaveTextContent(/outra conta/i)
    expect(document.body.textContent).toContain('Beatriz Souza')
    expect(document.body.textContent).not.toContain(A_NAME)
    watch.stop()
    expect(watch.leaks).toEqual([])

    // Each refused read went out once, with the page's account, and was never read again as the same account.
    const reads = http.requests(`GET /api/v1/${resource}`)
    const asA = reads.filter((request) => request.headers.get('X-Account-Id') === fixtures.me().user.id)
    expect(asA.length).toBeGreaterThan(0)
    expect(new Set(asA.map((request) => request.url)).size).toBe(asA.length)
    expect(reads.length - asA.length).toBeGreaterThan(0)
    // Nothing of the refusal stays in the cache as an error of a page.
    expect(client.getQueryCache().getAll().filter((query) => query.state.status === 'error')).toEqual([])
  })

  it('a screen shown from a fresh cache makes no request: it stays as it is until the tab comes back, which reads /me again', async () => {
    const { state, http } = server()
    renderApp(LIBRARY)
    expect(await screen.findAllByText(A_TITLE)).not.toHaveLength(0)
    const reads = http.requests('GET /api/v1/me').length

    // Another tab signs in as B. With no request made, this tab keeps showing A's own screen under A's own name.
    state.session = 'b'
    expect(screen.getAllByText(A_TITLE)).not.toHaveLength(0)
    expect(document.body.textContent).toContain(A_NAME)
    expect(http.requests('GET /api/v1/me')).toHaveLength(reads)

    await act(async () => {
      window.dispatchEvent(new Event('visibilitychange'))
    })

    expect(await screen.findByRole('status', { name: /conta/i })).toHaveTextContent(/outra conta/i)
    expect(screen.queryByText(A_TITLE)).not.toBeInTheDocument()
    expect(document.body.textContent).toContain('Beatriz Souza')
    expect(http.requests('GET /api/v1/me').length).toBeGreaterThan(reads)
  })
})
