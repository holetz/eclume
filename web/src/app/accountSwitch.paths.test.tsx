// Other ways the account of the tab changes (#742): a sign-in through the login form, with no shell mounted, still tells
// the person what was discarded, and a save of the previous account that waited for the network is dropped at the change.
import { onlineManager } from '@tanstack/react-query'
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { fixtures } from '../test/fixtures'
import { empty, mockFetch, problem } from '../test/http'
import { preloadRoute, renderApp } from '../test/render'
import { mockTranscriptApi, RECORDING_ID as RECORDING } from '../test/transcriptApi'
import { ME_KEY } from './session'

beforeAll(() => preloadRoute('/gravacoes/x', '/entrar'))

afterEach(() => {
  onlineManager.setOnline(true)
  vi.unstubAllGlobals()
  window.sessionStorage.clear()
})

const other = { ...fixtures.me(), user: { ...fixtures.me().user, id: 'outra-conta', name: 'Beatriz Souza' } }

describe('signing in through the login form', () => {
  async function signIn(previousAccount: string, entering: typeof other) {
    window.sessionStorage.setItem('eclume-conta', previousAccount)
    let signedIn = false
    mockFetch({
      'GET /api/v1/me': () => (signedIn ? entering : problem('unauthorized', 401)),
      'POST /api/v1/auth/login': () => {
        signedIn = true
        return empty(204)
      },
      'GET /api/v1/recordings': () => fixtures.recordingWeekPage(),
      'GET /api/v1/tags': () => fixtures.tagList(),
      'GET /api/v1/collections': () => fixtures.collectionPage(),
      'GET /api/v1/fields': () => fixtures.fieldPage(),
      'GET /api/v1/people': () => fixtures.personPage(),
    })
    renderApp('/entrar')
    await userEvent.type(await screen.findByLabelText('E-mail'), 'pessoa@example.com')
    await userEvent.type(screen.getByLabelText('Senha'), 'segredo-forte')
    await userEvent.click(screen.getByRole('button', { name: 'Entrar' }))
    await screen.findByText(entering.user.name)
  }

  it('another account than the tab\'s last one: the notice shows on the page it lands on', async () => {
    await signIn(fixtures.me().user.id, other)
    expect(await screen.findByRole('status', { name: /conta/i })).toHaveTextContent(/outra conta/i)
  })

  it('the same account signing in again: no notice', async () => {
    await signIn(other.user.id, other)
    expect(screen.queryByRole('status', { name: /conta/i })).not.toBeInTheDocument()
  })
})

describe('a save of the previous account that waits for the network', () => {
  it('is dropped at the change: nothing is sent when the network returns', async () => {
    const http = mockTranscriptApi()
    const user = userEvent.setup()
    const { client } = renderApp(`/gravacoes/${RECORDING}`)
    const section = await screen.findByRole('region', { name: 'Campos' })
    const collections = await within(section).findByRole('group', { name: 'Coleções' })
    await user.click(within(collections).getByRole('button', { name: 'Editar Coleções' }))

    act(() => onlineManager.setOnline(false))
    await user.click(within(collections).getByRole('button', { name: 'Salvar' }))
    await waitFor(() => expect(client.getMutationCache().getAll().some((mutation) => mutation.state.isPaused)).toBe(true))

    // The network is still down when the account changes (a sign-in elsewhere, seen by this tab's cache).
    await act(async () => {
      client.setQueryData(ME_KEY, other)
    })
    await screen.findByRole('status', { name: /conta/i })
    expect(client.getMutationCache().getAll()).toHaveLength(0)

    await act(async () => {
      onlineManager.setOnline(true)
      await new Promise((resolve) => setTimeout(resolve, 50))
    })
    expect(http.requests('PATCH /api/v1/recordings/:id')).toHaveLength(0)
  })
})
