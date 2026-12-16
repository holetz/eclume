// Going straight from one conversation to another on the same route (the sidebar, browser back and forward) keeps the
// page mounted. A question typed in the first must not follow to the second, where Send would put it into the wrong
// conversation (#736). Through the real page, route and query client; the second conversation is in the cache, as
// when it was opened before, so the page does not unmount in between.
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { fixtures } from '../../test/fixtures'
import { mockFetch } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'
import { sessionKey } from './agent'

beforeAll(() => preloadRoute('/agente'))

afterEach(() => vi.unstubAllGlobals())

const FIRST = fixtures.agentSession().id
const SECOND = '01928f3a-1c00-7a00-8000-000000000599'
const TYPED = 'PERGUNTA-DA-CONVERSA-A'

const detail = (id: string) => ({ ...fixtures.agentSession(), id, title: id === SECOND ? 'Conversa B' : 'Conversa A', messages: [], pending_files: [] })

async function twoConversations(extra: Parameters<typeof mockFetch>[0] = {}) {
  const http = mockFetch({
    'GET /api/v1/me': () => fixtures.me(),
    'GET /api/v1/agent/sessions': () => ({ items: [detail(FIRST), detail(SECOND)], next_cursor: null }),
    'GET /api/v1/agent/sessions/:id': (_request, params) => detail(params.id),
    'POST /api/v1/agent/sessions/:id/messages': () => fixtures.agentTurn(),
    'GET /api/v1/agent/sessions/:id/messages/:mid': () => fixtures.agentMessageDone(),
    'GET /api/v1/agent/skills': () => ({ items: [] }),
    ...extra,
  })
  const view = renderApp(`/agente/${FIRST}`)
  view.client.setQueryData(sessionKey(SECOND), detail(SECOND))
  await screen.findByRole('heading', { level: 1, name: 'Conversa A' })
  return { ...view, http }
}

const box = () => screen.getByRole('textbox', { name: 'Pergunta' })
const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 50)))

describe('from conversation A straight to conversation B', () => {
  it('a question typed in A is not in B after opening B from the sidebar, and nothing is sent', async () => {
    const { http } = await twoConversations()
    await userEvent.type(box(), TYPED)
    const recent = screen.getByRole('navigation', { name: 'Conversas recentes' })
    await userEvent.click(await within(recent).findByRole('link', { name: 'Conversa B' }))
    await screen.findByRole('heading', { level: 1, name: 'Conversa B' })
    await settle()
    expect(box()).toHaveValue('')
    expect(screen.getByRole('button', { name: 'Enviar' })).toBeDisabled()
    expect(http.requests('POST /api/v1/agent/sessions/:id/messages')).toHaveLength(0)
  })

  it('nor after browser back and forward', async () => {
    const { router, http } = await twoConversations()
    await act(async () => {
      void router.navigate(`/agente/${SECOND}`)
    })
    await screen.findByRole('heading', { level: 1, name: 'Conversa B' })
    await act(async () => {
      void router.navigate(-1)
    })
    await screen.findByRole('heading', { level: 1, name: 'Conversa A' })
    await userEvent.type(box(), TYPED)
    await act(async () => {
      void router.navigate(1)
    })
    await screen.findByRole('heading', { level: 1, name: 'Conversa B' })
    await settle()
    expect(box()).toHaveValue('')
    expect(http.requests('POST /api/v1/agent/sessions/:id/messages')).toHaveLength(0)
  })

  it('a question typed in a new conversation is not carried to a saved one', async () => {
    const { router } = await twoConversations()
    await act(async () => {
      void router.navigate('/agente')
    })
    await screen.findByRole('heading', { level: 1, name: 'Nova conversa' })
    await userEvent.type(box(), TYPED)
    await act(async () => {
      void router.navigate(`/agente/${SECOND}`)
    })
    await screen.findByRole('heading', { level: 1, name: 'Conversa B' })
    await settle()
    expect(box()).toHaveValue('')
  })

  it('a new answer or a refresh in the same conversation keeps what is being typed', async () => {
    const { client } = await twoConversations()
    await userEvent.type(box(), TYPED)
    await act(async () => {
      await client.invalidateQueries({ queryKey: sessionKey(FIRST), exact: true })
    })
    await settle()
    expect(box()).toHaveValue(TYPED)
  })

  it('the answer to a question sent from A does not erase what was typed in B meanwhile', async () => {
    let release: () => void = () => undefined
    const gate = new Promise<void>((resolve) => {
      release = resolve
    })
    const { router } = await twoConversations({
      'POST /api/v1/agent/sessions/:id/messages': async () => {
        await gate
        return fixtures.agentTurn()
      },
    })
    await userEvent.type(box(), 'enviada-na-A')
    await userEvent.click(screen.getByRole('button', { name: 'Enviar' }))
    await act(async () => {
      void router.navigate(`/agente/${SECOND}`)
    })
    await screen.findByRole('heading', { level: 1, name: 'Conversa B' })
    await userEvent.type(box(), 'digitada-na-B')
    await act(async () => {
      release()
    })
    await settle()
    await waitFor(() => expect(box()).toHaveValue('digitada-na-B'))
  })
})
