// A delete of person A that ends after the person left through a route that unmounts the page (the list, another area)
// and came back to A: A's own page is on show, so it goes to the list. Left for good, it does not navigate (#746).
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { clearLateNotices } from '../../app/lateNotice'
import { fixtures } from '../../test/fixtures'
import { empty, mockFetch } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'

beforeAll(() => preloadRoute('/pessoas/x', '/pessoas', '/tags'))

afterEach(() => {
  vi.unstubAllGlobals()
  clearLateNotices()
})

const FIRST = fixtures.person().id
// The id in the address, when the answer carries another one (the contract mock answers any id with its example).
const OTHER_ROUTE = '01928f3a-1c00-7a00-8000-0000000007ff'
const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 50)))

async function pendingDelete(route = FIRST) {
  let open!: () => void
  const opened = new Promise<void>((resolve) => (open = resolve))
  const http = mockFetch({
    'GET /api/v1/me': () => fixtures.me(),
    'GET /api/v1/people/:id': () => fixtures.person(),
    'GET /api/v1/people/:id/transcripts': () => fixtures.transcriptPage(),
    'GET /api/v1/people/:id/voiceprint': () => fixtures.voiceprint(),
    'GET /api/v1/people': () => fixtures.personPage(),
    'GET /api/v1/search': () => fixtures.searchPage(),
    'GET /api/v1/tags': () => fixtures.tagList(),
    'GET /api/v1/me/tag-assignment': () => ({ auto_fill: false, instructions: '', mode: 'fixed', new_limit: 0, catalog_count: 0, catalog_limit: 100 }),
    'DELETE /api/v1/people/:id': async () => {
      await opened
      return empty()
    },
  })
  const view = renderApp(`/pessoas/${route}`)
  await userEvent.click(await screen.findByRole('button', { name: 'Editar' }))
  await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Excluir pessoa' }))
  await userEvent.click(within(screen.getByRole('dialog', { name: 'Excluir Rafael Lima?' })).getByRole('button', { name: 'Excluir pessoa' }))
  await waitFor(() => expect(http.requests('DELETE /api/v1/people/:id')).toHaveLength(1))
  const go = async (path: string) => {
    await act(async () => {
      void view.router.navigate(path)
    })
    await settle()
  }
  return { ...view, open, go }
}

describe('a person delete that ends after the page was unmounted and A came back', () => {
  it.each(['/pessoas', '/tags'])('through %s: A is on show again, so it goes to the list', async (away) => {
    const { go, open, router } = await pendingDelete()
    await go(away)
    await go(`/pessoas/${FIRST}`)
    await screen.findByRole('heading', { level: 1, name: 'Rafael Lima' })
    open()
    await waitFor(() => expect(router.state.location.pathname).toBe('/pessoas'))
  })

  it('left for good (the list, then no return) does not navigate', async () => {
    const { go, open, router } = await pendingDelete()
    await go('/tags')
    open()
    await settle()
    expect(router.state.location.pathname).toBe('/tags')
  })

  it('the answer carries another id than the route: the route decides, so it goes to the list', async () => {
    const { open, router } = await pendingDelete(OTHER_ROUTE)
    open()
    await waitFor(() => expect(router.state.location.pathname).toBe('/pessoas'))
  })

  it('the answer carries another id than the route: the page of the id in the answer is not the one that asked', async () => {
    const { go, open, router } = await pendingDelete(OTHER_ROUTE)
    await go(`/pessoas/${FIRST}`)
    open()
    await settle()
    expect(router.state.location.pathname).toBe(`/pessoas/${FIRST}`)
  })
})
