// Text typed in the Agent is not kept for another account: when the account of the tab changes (#742), the typed
// question of the previous account is gone with its session, in the new conversation and in the one that was open
// (the text is kept per conversation in a store of the session, `work.ts`, so the session ending is what clears it).
import { act, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { ME_KEY } from '../../app/session'
import { fixtures } from '../../test/fixtures'
import { mockFetch } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'

beforeAll(() => preloadRoute('/agente'))

afterEach(() => {
  vi.unstubAllGlobals()
  window.sessionStorage.clear()
})

const SESSION = fixtures.agentSession().id
const other = { ...fixtures.me(), user: { ...fixtures.me().user, id: 'outra-conta', name: 'Beatriz Souza' } }

function server() {
  const state = { account: 'a' as 'a' | 'b' }
  mockFetch({
    'GET /api/v1/me': () => (state.account === 'a' ? fixtures.me() : other),
    'GET /api/v1/agent/sessions': () => ({ items: [{ ...fixtures.agentSession(), title: 'Conversa A' }], next_cursor: null }),
    'GET /api/v1/agent/sessions/:id': () => ({
      ...fixtures.agentSession(),
      title: 'Conversa A',
      messages: [],
      pending_files: [],
    }),
    'GET /api/v1/agent/skills': () => ({ items: [] }),
  })
  return state
}

const box = () => screen.findByRole('textbox', { name: 'Pergunta' }) as Promise<HTMLTextAreaElement>

describe('the Agent after the account of the tab changes', () => {
  it.each([
    ['the new conversation', '/agente'],
    ['an open conversation', `/agente/${SESSION}`],
  ])('the question typed in %s is gone', async (_name, path) => {
    const state = server()
    const { client } = renderApp(path)
    await userEvent.type(await box(), 'pergunta da conta A')
    expect((await box()).value).toBe('pergunta da conta A')

    state.account = 'b'
    await act(() => client.refetchQueries({ queryKey: ME_KEY }))

    await screen.findByRole('status', { name: /conta/i })
    await waitFor(async () => expect((await box()).value).toBe(''))
    expect(screen.queryByDisplayValue('pergunta da conta A')).not.toBeInTheDocument()
  })
})
