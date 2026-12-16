// Going straight from one person to another on the same route (browser back and forward, a link) keeps the page
// mounted. The edit dialog open on the first person must not follow to the second, where Save would write the first
// one's details onto it (#736). Through the real page, route and query client; the second person is in the cache,
// as when it was opened before, so the page does not unmount in between.
import { act, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { fixtures } from '../../test/fixtures'
import { mockFetch } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'
import { PEOPLE_KEY } from './queries'

beforeAll(() => preloadRoute('/pessoas/x'))

afterEach(() => vi.unstubAllGlobals())

const FIRST = fixtures.person().id
const SECOND = '01928f3a-1c00-7a00-8000-000000000399'
const TYPED = 'DADOS-DA-PESSOA-A'

const beatriz = () => ({ ...fixtures.person(), id: SECOND, name: 'Beatriz Souza' })

async function twoPeople() {
  const http = mockFetch({
    'GET /api/v1/me': () => fixtures.me(),
    'GET /api/v1/people/:id': (_request, params) => (params.id === SECOND ? beatriz() : fixtures.person()),
    'GET /api/v1/people/:id/transcripts': () => fixtures.transcriptPage(),
    'GET /api/v1/people/:id/voiceprint': () => fixtures.voiceprint(),
    'GET /api/v1/people': () => fixtures.personPage(),
    'GET /api/v1/search': () => fixtures.searchPage(),
    'PATCH /api/v1/people/:id': () => fixtures.person(),
  })
  const view = renderApp(`/pessoas/${FIRST}`)
  view.client.setQueryData([...PEOPLE_KEY, SECOND], beatriz())
  await screen.findByRole('heading', { level: 1, name: 'Rafael Lima' })
  return { ...view, http }
}

async function openAndType() {
  await userEvent.click(await screen.findByRole('button', { name: 'Editar' }))
  const dialog = within(screen.getByRole('dialog', { name: 'Editar pessoa' }))
  const name = dialog.getByRole('textbox', { name: /Nome/ })
  await userEvent.clear(name)
  await userEvent.type(name, TYPED)
}

const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 50)))

describe('from person A straight to person B', () => {
  it('an open edit dialog does not follow by link, and nothing of A is written onto B', async () => {
    const { router, http } = await twoPeople()
    await openAndType()
    await act(async () => {
      void router.navigate(`/pessoas/${SECOND}`)
    })
    await screen.findByRole('heading', { level: 1, name: 'Beatriz Souza' })
    await settle()
    expect(screen.queryByRole('dialog', { name: 'Editar pessoa' })).not.toBeInTheDocument()
    expect(screen.queryByDisplayValue(TYPED)).not.toBeInTheDocument()
    expect(http.requests('PATCH /api/v1/people/:id')).toHaveLength(0)
  })

  it('an open edit dialog does not follow by browser back and forward either', async () => {
    const { router, http } = await twoPeople()
    await act(async () => {
      void router.navigate(`/pessoas/${SECOND}`)
    })
    await screen.findByRole('heading', { level: 1, name: 'Beatriz Souza' })
    await act(async () => {
      void router.navigate(-1)
    })
    await screen.findByRole('heading', { level: 1, name: 'Rafael Lima' })
    await openAndType()
    await act(async () => {
      void router.navigate(1)
    })
    await screen.findByRole('heading', { level: 1, name: 'Beatriz Souza' })
    await settle()
    expect(screen.queryByRole('dialog', { name: 'Editar pessoa' })).not.toBeInTheDocument()
    expect(screen.queryByDisplayValue(TYPED)).not.toBeInTheDocument()
    expect(http.requests('PATCH /api/v1/people/:id')).toHaveLength(0)
  })

  it('a background refresh of the same person keeps the dialog and what is typed', async () => {
    const { client } = await twoPeople()
    await openAndType()
    await act(async () => {
      await client.invalidateQueries({ queryKey: [...PEOPLE_KEY, FIRST], exact: true })
    })
    await settle()
    expect(screen.getByRole('dialog', { name: 'Editar pessoa' })).toBeInTheDocument()
    expect(screen.getByDisplayValue(TYPED)).toBeInTheDocument()
  })
})
