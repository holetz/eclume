// A save or a delete of person A that is still in flight when the person leaves A (#746). The page on show when the
// request ends decides: a delete that ends away from A does not pull the person off the page they are on, and a save
// of A that fails away from its form says so. Through the real page, route and query client; the second person is in
// the cache, so going straight to it keeps the page mounted.
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { clearUserQueries } from '../../app/accountScope'
import { clearLateNotices } from '../../app/lateNotice'
import { fixtures } from '../../test/fixtures'
import { empty, mockFetch, problem } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'
import { PEOPLE_KEY } from './queries'

beforeAll(() => preloadRoute('/pessoas/x', '/tags'))

afterEach(() => {
  vi.unstubAllGlobals()
  clearLateNotices()
})

const FIRST = fixtures.person().id
const SECOND = '01928f3a-1c00-7a00-8000-000000000399'
const TYPED = 'DADOS-DA-PESSOA-B'

const beatriz = () => ({ ...fixtures.person(), id: SECOND, name: 'Beatriz Souza' })

/** A request that answers when the test says so. */
function gate() {
  let open!: () => void
  const opened = new Promise<void>((resolve) => (open = resolve))
  return { opened, open }
}

async function twoPeople(extra: Parameters<typeof mockFetch>[0]) {
  const http = mockFetch({
    'GET /api/v1/me': () => fixtures.me(),
    'GET /api/v1/people/:id': (_request, params) => (params.id === SECOND ? beatriz() : fixtures.person()),
    'GET /api/v1/people/:id/transcripts': () => fixtures.transcriptPage(),
    'GET /api/v1/people/:id/voiceprint': () => fixtures.voiceprint(),
    'GET /api/v1/people': () => fixtures.personPage(),
    'GET /api/v1/search': () => fixtures.searchPage(),
    'GET /api/v1/tags': () => fixtures.tagList(),
    'GET /api/v1/me/tag-assignment': () => ({ auto_fill: false, instructions: '', mode: 'fixed', new_limit: 0, catalog_count: 0, catalog_limit: 100 }),
    ...extra,
  })
  const view = renderApp(`/pessoas/${FIRST}`)
  view.client.setQueryData([...PEOPLE_KEY, SECOND], beatriz())
  await screen.findByRole('heading', { level: 1, name: 'Rafael Lima' })
  return { ...view, http }
}

const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 50)))

async function leaveTo(router: Awaited<ReturnType<typeof twoPeople>>['router'], path: string) {
  await act(async () => {
    void router.navigate(path)
  })
  await settle()
}

/** Confirms the deletion of the person on show; the request is the test's to answer. */
async function confirmDelete(http: Awaited<ReturnType<typeof twoPeople>>['http']) {
  await userEvent.click(await screen.findByRole('button', { name: 'Editar' }))
  await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Excluir pessoa' }))
  const confirm = screen.getByRole('dialog', { name: 'Excluir Rafael Lima?' })
  await userEvent.click(within(confirm).getByRole('button', { name: 'Excluir pessoa' }))
  await waitFor(() => expect(http.requests('DELETE /api/v1/people/:id')).toHaveLength(1))
}

/** Opens the edit form of the person on show and types in it. */
async function typeInEdit(text: string) {
  await userEvent.click(await screen.findByRole('button', { name: 'Editar' }))
  const name = within(screen.getByRole('dialog', { name: 'Editar pessoa' })).getByRole('textbox', { name: /Nome/ })
  await userEvent.clear(name)
  await userEvent.type(name, text)
}

describe('a delete of A that ends after the person left A', () => {
  it('does not navigate when the person is on B: B keeps its page and its form text', async () => {
    const release = gate()
    const { router, http } = await twoPeople({
      'DELETE /api/v1/people/:id': async () => {
        await release.opened
        return empty()
      },
    })
    await confirmDelete(http)
    await leaveTo(router, `/pessoas/${SECOND}`)
    await screen.findByRole('heading', { level: 1, name: 'Beatriz Souza' })
    await typeInEdit(TYPED)
    release.open()
    await settle()
    expect(router.state.location.pathname).toBe(`/pessoas/${SECOND}`)
    expect(screen.getByDisplayValue(TYPED)).toBeInTheDocument()
  })

  it('still goes to the list when it ends on A\'s own page', async () => {
    const release = gate()
    const { http } = await twoPeople({
      'DELETE /api/v1/people/:id': async () => {
        await release.opened
        return empty()
      },
    })
    await confirmDelete(http)
    release.open()
    expect(await screen.findByRole('heading', { level: 1, name: 'Pessoas' })).toBeInTheDocument()
  })

  it('still goes to the list when the person left A and came back to it before the end', async () => {
    const release = gate()
    const { router, http } = await twoPeople({
      'DELETE /api/v1/people/:id': async () => {
        await release.opened
        return empty()
      },
    })
    await confirmDelete(http)
    await leaveTo(router, `/pessoas/${SECOND}`)
    await screen.findByRole('heading', { level: 1, name: 'Beatriz Souza' })
    await leaveTo(router, `/pessoas/${FIRST}`)
    await screen.findByRole('heading', { level: 1, name: 'Rafael Lima' })
    release.open()
    expect(await screen.findByRole('heading', { level: 1, name: 'Pessoas' })).toBeInTheDocument()
  })

  it('does not navigate when the person left the area entirely', async () => {
    const release = gate()
    const { router, http } = await twoPeople({
      'DELETE /api/v1/people/:id': async () => {
        await release.opened
        return empty()
      },
    })
    await confirmDelete(http)
    await leaveTo(router, '/tags')
    release.open()
    await settle()
    expect(router.state.location.pathname).toBe('/tags')
  })

  it('does not navigate after an account change', async () => {
    const release = gate()
    const { router, client, http } = await twoPeople({
      'DELETE /api/v1/people/:id': async () => {
        await release.opened
        return empty()
      },
    })
    await confirmDelete(http)
    await act(async () => clearUserQueries(client))
    release.open()
    await settle()
    expect(router.state.location.pathname).not.toBe('/pessoas')
  })
})

describe('a save of A that fails after the person left A', () => {
  async function saveAndLeave(answer: () => unknown) {
    const release = gate()
    const view = await twoPeople({
      'PATCH /api/v1/people/:id': async () => {
        await release.opened
        return answer()
      },
    })
    await typeInEdit('Rafael Alterado')
    await userEvent.click(within(screen.getByRole('dialog', { name: 'Editar pessoa' })).getByRole('button', { name: 'Salvar' }))
    await waitFor(() => expect(view.http.requests('PATCH /api/v1/people/:id')).toHaveLength(1))
    return { ...view, release }
  }

  it('says that A was not saved, and leaves the form of B alone', async () => {
    const { router, release } = await saveAndLeave(() => problem('internal_error', 500))
    await leaveTo(router, `/pessoas/${SECOND}`)
    await screen.findByRole('heading', { level: 1, name: 'Beatriz Souza' })
    await typeInEdit(TYPED)
    release.open()
    const notice = await screen.findByRole('alert')
    expect(notice).toHaveTextContent('Rafael Lima')
    expect(notice).toHaveTextContent('não foram salvas')
    expect(screen.getByRole('dialog', { name: 'Editar pessoa' })).toBeInTheDocument()
    expect(screen.getByDisplayValue(TYPED)).toBeInTheDocument()
  })

  it('says it also when the person came back to A, whose form is gone', async () => {
    const { router, release } = await saveAndLeave(() => problem('not_found', 404))
    await leaveTo(router, `/pessoas/${SECOND}`)
    await leaveTo(router, `/pessoas/${FIRST}`)
    await screen.findByRole('heading', { level: 1, name: 'Rafael Lima' })
    release.open()
    expect(await screen.findByRole('alert')).toHaveTextContent('Rafael Lima')
  })

  it('says it also when the person left the area entirely', async () => {
    const { router, release } = await saveAndLeave(() => problem('internal_error', 500))
    await leaveTo(router, '/tags')
    release.open()
    expect(await screen.findByRole('alert')).toHaveTextContent('Rafael Lima')
  })

  it('a save that succeeds stays silent', async () => {
    const { router, release } = await saveAndLeave(() => ({ ...fixtures.person(), name: 'Rafael Alterado' }))
    await leaveTo(router, `/pessoas/${SECOND}`)
    release.open()
    await settle()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('on A\'s own form the error stays in the form, with no second notice', async () => {
    const { release } = await saveAndLeave(() => problem('internal_error', 500))
    release.open()
    const dialog = screen.getByRole('dialog', { name: 'Editar pessoa' })
    await within(dialog).findByRole('alert')
    expect(screen.getAllByRole('alert')).toHaveLength(1)
  })

  it('shows nothing after an account change', async () => {
    const { router, client, release } = await saveAndLeave(() => problem('internal_error', 500))
    await leaveTo(router, `/pessoas/${SECOND}`)
    await act(async () => clearUserQueries(client))
    release.open()
    await settle()
    expect(screen.queryByText(/não foram salvas/i)).not.toBeInTheDocument()
  })
})
