// Going straight from one conversation to another on the same route (the sidebar, browser back and forward) keeps the
// page mounted. A question typed in the first must not follow to the second, where Send would put it into the wrong
// conversation (#736). Through the real page, route and query client; the second conversation is in the cache, as
// when it was opened before, so the page does not unmount in between.
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { fixtures } from '../../test/fixtures'
import { mockFetch, problem } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'
import { sessionKey } from './agent'

beforeAll(() => preloadRoute('/agente'))

afterEach(() => vi.unstubAllGlobals())

const FIRST = fixtures.agentSession().id
const SECOND = '01928f3a-1c00-7a00-8000-000000000599'
const TYPED = 'PERGUNTA-DA-CONVERSA-A'

const CREATED = '01928f3a-1c00-7a00-8000-000000000598'
const TITLES: Record<string, string> = { [FIRST]: 'Conversa A', [SECOND]: 'Conversa B', [CREATED]: 'Conversa C' }

const detail = (id: string) => ({ ...fixtures.agentSession(), id, title: TITLES[id], messages: [], pending_files: [] })

async function twoConversations(extra: Parameters<typeof mockFetch>[0] = {}) {
  const http = mockFetch({
    'GET /api/v1/me': () => fixtures.me(),
    'GET /api/v1/agent/sessions': () => ({ items: [detail(FIRST), detail(SECOND)], next_cursor: null }),
    'POST /api/v1/agent/sessions': () => ({ ...fixtures.agentSession(), id: CREATED, title: 'Conversa C' }),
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

  describe('what is kept per conversation (#736 review)', () => {
    const goTo = async (router: Awaited<ReturnType<typeof twoConversations>>['router'], path: string, title: string) => {
      await act(async () => {
        void router.navigate(path)
      })
      await screen.findByRole('heading', { level: 1, name: title })
    }
    const gate = () => {
      let release: () => void = () => undefined
      const promise = new Promise<void>((resolve) => {
        release = resolve
      })
      return { promise, release: () => release() }
    }

    it('returning to the conversation the first question created does not bring the text typed in another', async () => {
      const { router } = await twoConversations()
      await goTo(router, '/agente', 'Nova conversa')
      await userEvent.type(box(), 'primeira pergunta')
      await userEvent.click(screen.getByRole('button', { name: 'Enviar' }))
      await screen.findByRole('heading', { level: 1, name: 'Conversa C' })
      await waitFor(() => expect(box()).toHaveValue(''))
      await goTo(router, `/agente/${SECOND}`, 'Conversa B')
      await userEvent.type(box(), 'digitada-na-B')
      await goTo(router, `/agente/${CREATED}`, 'Conversa C')
      await settle()
      expect(box()).toHaveValue('')
      await goTo(router, `/agente/${SECOND}`, 'Conversa B')
      expect(box()).toHaveValue('digitada-na-B')
    })

    it('a send from A that fails after opening B keeps the question for A, with the error, and shows none on B', async () => {
      const g = gate()
      const { router } = await twoConversations({
        'POST /api/v1/agent/sessions/:id/messages': async () => {
          await g.promise
          return problem('internal', 500)
        },
      })
      await userEvent.type(box(), 'pergunta-da-A')
      await userEvent.click(screen.getByRole('button', { name: 'Enviar' }))
      await goTo(router, `/agente/${SECOND}`, 'Conversa B')
      await act(async () => {
        g.release()
      })
      await settle()
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
      await goTo(router, `/agente/${FIRST}`, 'Conversa A')
      expect(box()).toHaveValue('pergunta-da-A')
      expect(await screen.findByRole('alert')).toBeInTheDocument()
    })

    it('opening B while the first send still creates a conversation stays on B with its text', async () => {
      const g = gate()
      const { router } = await twoConversations({
        'POST /api/v1/agent/sessions': async () => {
          await g.promise
          return { ...fixtures.agentSession(), id: CREATED, title: 'Conversa C' }
        },
      })
      await goTo(router, '/agente', 'Nova conversa')
      await userEvent.type(box(), 'primeira pergunta')
      await userEvent.click(screen.getByRole('button', { name: 'Enviar' }))
      await goTo(router, `/agente/${SECOND}`, 'Conversa B')
      await userEvent.type(box(), 'digitada-na-B')
      await act(async () => {
        g.release()
      })
      await settle()
      expect(router.state.location.pathname).toBe(`/agente/${SECOND}`)
      expect(box()).toHaveValue('digitada-na-B')
    })

    it('an upload error of A does not show on B', async () => {
      const { router } = await twoConversations()
      const big = new File(['x'], 'grande.pdf', { type: 'application/pdf' })
      Object.defineProperty(big, 'size', { value: 11 * 1024 * 1024 })
      await userEvent.upload(await screen.findByLabelText('Arquivos para anexar'), big)
      expect(await screen.findByRole('alert')).toHaveTextContent('grande.pdf passa de 10 MB.')
      await goTo(router, `/agente/${SECOND}`, 'Conversa B')
      await settle()
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
      await goTo(router, `/agente/${FIRST}`, 'Conversa A')
      expect(screen.getByRole('alert')).toHaveTextContent('grande.pdf passa de 10 MB.')
    })

    it('a successful retry of an answer does not erase the draft being typed', async () => {
      const user = fixtures.agentSessionDetail().messages[0]
      const failed = { ...fixtures.agentMessageDone(), status: 'failed' as const, content: '', error: { code: 'x', message: 'falhou' } }
      const { http } = await twoConversations({
        'GET /api/v1/agent/sessions/:id': (_request, params) => ({ ...detail(params.id), messages: params.id === FIRST ? [user, failed] : [] }),
        'GET /api/v1/agent/sessions/:id/messages/:mid': () => failed,
      })
      await userEvent.type(box(), 'rascunho')
      await userEvent.click(await screen.findByRole('button', { name: 'Tentar de novo' }))
      await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions/:id/messages')).toHaveLength(1))
      await settle()
      expect(box()).toHaveValue('rascunho')
    })
  })
})
