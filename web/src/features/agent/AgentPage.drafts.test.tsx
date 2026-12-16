// The typed text of the Agent belongs to its conversation (holetz/eclume#744): what is typed in A is never shown or
// sent in B, a question that fails keeps its text in the conversation it was asked in, and the conversation created by
// the first question keeps the text while it is created. Through the real page, route and sidebar.
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { setLocale } from '../../i18n'
import { fixtures } from '../../test/fixtures'
import { empty, mockFetch, problem } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'
import { AGENT_POLL_MS } from './agent'

beforeAll(() => preloadRoute('/agente', '/agente/conversas'))

beforeEach(() => vi.useFakeTimers({ shouldAdvanceTime: true }))
afterEach(async () => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  await setLocale('pt-BR')
})

const A = fixtures.agentSession().id
const B = '01928f3a-1c00-7a00-8000-000000000a02'
const CREATED = '01928f3a-1c00-7a00-8000-000000000a03'
const sessions = [
  { ...fixtures.agentSession(), id: A, title: 'Conversa A' },
  { ...fixtures.agentSession(), id: B, title: 'Conversa B' },
]

function detail(id: string, extra: Record<string, unknown> = {}) {
  const found = sessions.find((session) => session.id === id)
  return { ...(found ?? { ...fixtures.agentSession(), id, title: '' }), messages: [], pending_files: [], ...extra }
}

function gate() {
  let open!: () => void
  const opened = new Promise<void>((resolve) => (open = resolve))
  return { opened, open }
}

function mockAgent(extra: Parameters<typeof mockFetch>[0] = {}) {
  return mockFetch({
    'GET /api/v1/me': () => fixtures.me(),
    'GET /api/v1/agent/sessions': () => ({ items: sessions, next_cursor: null }),
    'POST /api/v1/agent/sessions': () => ({ ...fixtures.agentSession(), id: CREATED }),
    'GET /api/v1/agent/sessions/:id': (_request, params) => detail(params.id),
    'POST /api/v1/agent/sessions/:id/messages': () => fixtures.agentTurn(),
    'GET /api/v1/agent/sessions/:id/messages/:mid': () => fixtures.agentMessageDone(),
    'POST /api/v1/agent/sessions/:id/files': () => fixtures.agentFileInput(),
    'DELETE /api/v1/agent/sessions/:id/files/:fid': () => empty(),
    'GET /api/v1/agent/skills': () => ({ items: [] }),
    ...extra,
  })
}

const box = () => screen.findByRole('textbox', { name: 'Pergunta' }) as Promise<HTMLTextAreaElement>
const send = () => userEvent.click(screen.getByRole('button', { name: 'Enviar' }))
const open = (title: string) =>
  userEvent.click(within(screen.getByRole('navigation', { name: 'Conversas recentes' })).getByRole('link', { name: title }))
const sidebar = async (title: string) =>
  within(await screen.findByRole('navigation', { name: 'Conversas recentes' })).findByRole('link', { name: title })

describe('Agent drafts', () => {
  it('shows and sends only the text of the conversation on screen, by the sidebar, the link and back and forward', async () => {
    const http = mockAgent()
    const { router } = renderApp(`/agente/${A}`)
    await userEvent.type(await box(), 'texto de A')
    await sidebar('Conversa B')
    await open('Conversa B')
    await waitFor(() => expect(router.state.location.pathname).toBe(`/agente/${B}`))
    expect((await box()).value).toBe('')
    expect(screen.getByRole('button', { name: 'Enviar' })).toBeDisabled()

    await userEvent.type(await box(), 'texto de B')
    await act(async () => {
      await router.navigate(`/agente/${A}`)
    })
    await waitFor(async () => expect((await box()).value).toBe('texto de A'))

    await act(async () => {
      await router.navigate(-1)
    })
    await waitFor(async () => expect((await box()).value).toBe('texto de B'))
    await act(async () => {
      await router.navigate(1)
    })
    await waitFor(async () => expect((await box()).value).toBe('texto de A'))

    await act(async () => {
      await router.navigate(`/agente/${B}`)
    })
    await waitFor(async () => expect((await box()).value).toBe('texto de B'))
    await send()
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions/:id/messages')).toHaveLength(1))
    const [request] = http.requests('POST /api/v1/agent/sessions/:id/messages')
    expect(new URL(request.url).pathname).toBe(`/api/v1/agent/sessions/${B}/messages`)
    expect(await request.json()).toEqual({ message: 'texto de B', attachments: [] })
    await waitFor(async () => expect((await box()).value).toBe(''))
    await act(async () => {
      await router.navigate(`/agente/${A}`)
    })
    await waitFor(async () => expect((await box()).value).toBe('texto de A'))
  })

  it('a question that fails after leaving keeps its text, and its error, in the conversation it was asked in', async () => {
    const held = gate()
    mockAgent({
      'POST /api/v1/agent/sessions/:id/messages': async () => {
        await held.opened
        return problem('rate_limited', 429, { detail: 'Já há 2 perguntas em andamento.' })
      },
    })
    const { router } = renderApp(`/agente/${A}`)
    await userEvent.type(await box(), 'pergunta de A')
    await send()
    await sidebar('Conversa B')
    await open('Conversa B')
    await waitFor(() => expect(router.state.location.pathname).toBe(`/agente/${B}`))
    expect((await box()).value).toBe('')
    held.open()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(50)
    })
    expect((await box()).value).toBe('')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()

    await act(async () => {
      await router.navigate(`/agente/${A}`)
    })
    await waitFor(async () => expect((await box()).value).toBe('pergunta de A'))
    expect(await screen.findByRole('alert')).toHaveTextContent(/Muitas requisições seguidas/)
  })

  it('a question that succeeds after leaving clears only the draft of its own conversation', async () => {
    const held = gate()
    mockAgent({
      'POST /api/v1/agent/sessions/:id/messages': async () => {
        await held.opened
        return fixtures.agentTurn()
      },
    })
    const { router } = renderApp(`/agente/${A}`)
    await userEvent.type(await box(), 'pergunta de A')
    await send()
    await sidebar('Conversa B')
    await open('Conversa B')
    await waitFor(() => expect(router.state.location.pathname).toBe(`/agente/${B}`))
    await userEvent.type(await box(), 'rascunho de B')
    held.open()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(50)
    })
    expect((await box()).value).toBe('rascunho de B')
    await act(async () => {
      await router.navigate(`/agente/${A}`)
    })
    await waitFor(async () => expect((await box()).value).toBe(''))
  })

  it('the first question keeps its text with the conversation it creates, and opening another one meanwhile neither jumps nor erases', async () => {
    const held = gate()
    const http = mockAgent({
      'POST /api/v1/agent/sessions': async () => {
        await held.opened
        return { ...fixtures.agentSession(), id: CREATED }
      },
      'POST /api/v1/agent/sessions/:id/messages': () =>
        problem('rate_limited', 429, { detail: 'Já há 2 perguntas em andamento.' }),
    })
    const { router } = renderApp('/agente')
    await userEvent.type(await box(), 'primeira pergunta')
    await send()
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions')).toHaveLength(1))
    await sidebar('Conversa B')
    await open('Conversa B')
    await waitFor(() => expect(router.state.location.pathname).toBe(`/agente/${B}`))
    await userEvent.type(await box(), 'texto de B')
    held.open()
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions/:id/messages')).toHaveLength(1))
    expect(new URL(http.requests('POST /api/v1/agent/sessions/:id/messages')[0].url).pathname).toBe(
      `/api/v1/agent/sessions/${CREATED}/messages`,
    )
    await act(async () => {
      await vi.advanceTimersByTimeAsync(50)
    })
    expect(router.state.location.pathname).toBe(`/agente/${B}`)
    expect((await box()).value).toBe('texto de B')

    await act(async () => {
      await router.navigate(`/agente/${CREATED}`)
    })
    await waitFor(async () => expect((await box()).value).toBe('primeira pergunta'))
    await act(async () => {
      await router.navigate('/agente')
    })
    await waitFor(async () => expect((await box()).value).toBe(''))
  })

  it('the first question, left on its screen, goes on to the created conversation with its text', async () => {
    const http = mockAgent({
      'POST /api/v1/agent/sessions/:id/messages': () =>
        problem('rate_limited', 429, { detail: 'Já há 2 perguntas em andamento.' }),
    })
    const { router } = renderApp('/agente')
    await userEvent.type(await box(), 'primeira pergunta')
    await send()
    await waitFor(() => expect(router.state.location.pathname).toBe(`/agente/${CREATED}`))
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions/:id/messages')).toHaveLength(1))
    expect((await box()).value).toBe('primeira pergunta')
    expect(await screen.findByRole('alert')).toHaveTextContent(/Muitas requisições seguidas/)
  })

  it('the first file carries the typed text to the conversation it creates', async () => {
    const held = gate()
    const http = mockAgent({
      'POST /api/v1/agent/sessions': async () => {
        await held.opened
        return { ...fixtures.agentSession(), id: CREATED }
      },
    })
    const { router } = renderApp('/agente')
    await userEvent.type(await box(), 'texto antes do arquivo')
    await userEvent.upload(
      screen.getByLabelText('Arquivos para anexar'),
      new File(['%PDF-1.4'], 'ata.pdf', { type: 'application/pdf' }),
    )
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions')).toHaveLength(1))
    await sidebar('Conversa B')
    await open('Conversa B')
    await waitFor(() => expect(router.state.location.pathname).toBe(`/agente/${B}`))
    held.open()
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions/:id/files')).toHaveLength(1))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(50)
    })
    expect(router.state.location.pathname).toBe(`/agente/${B}`)
    expect((await box()).value).toBe('')
    await act(async () => {
      await router.navigate(`/agente/${CREATED}`)
    })
    await waitFor(async () => expect((await box()).value).toBe('texto antes do arquivo'))
  })

  it('"Try again" sends only the old question and leaves the draft as it is', async () => {
    const failed = {
      ...fixtures.agentTurn().answer,
      status: 'failed' as const,
      error: { code: 'no_provider', message: 'Nenhum provider habilitado para o chat.' },
    }
    const http = mockAgent({
      'GET /api/v1/agent/sessions/:id': (_request, params) =>
        detail(params.id, { messages: [fixtures.agentTurn().question, failed] }),
      'GET /api/v1/agent/sessions/:id/messages/:mid': () => failed,
    })
    renderApp(`/agente/${A}`)
    await userEvent.type(await box(), 'rascunho novo')
    await userEvent.click(await screen.findByRole('button', { name: 'Tentar de novo' }))
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions/:id/messages')).toHaveLength(1))
    expect(await http.requests('POST /api/v1/agent/sessions/:id/messages')[0].json()).toEqual({
      message: 'Liste os prazos da ata e do kickoff numa tabela.',
      attachments: [],
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(50)
    })
    expect((await box()).value).toBe('rascunho novo')
  })

  it('files not sent stay with their own conversation: absent in the next one, back when returning, nothing deleted', async () => {
    const file = fixtures.agentFileInput()
    const http = mockAgent({
      'GET /api/v1/agent/sessions/:id': (_request, params) =>
        detail(params.id, params.id === A ? { pending_files: [file] } : {}),
    })
    const { router } = renderApp(`/agente/${A}`)
    expect(await screen.findByRole('list', { name: 'Anexos da próxima pergunta' })).toBeInTheDocument()
    await sidebar('Conversa B')
    await open('Conversa B')
    await waitFor(() => expect(router.state.location.pathname).toBe(`/agente/${B}`))
    await box()
    expect(screen.queryByRole('list', { name: 'Anexos da próxima pergunta' })).not.toBeInTheDocument()
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    await userEvent.type(await box(), 'texto de B')
    await send()
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions/:id/messages')).toHaveLength(1))
    expect(await http.requests('POST /api/v1/agent/sessions/:id/messages')[0].json()).toEqual({
      message: 'texto de B',
      attachments: [],
    })
    await act(async () => {
      await router.navigate(`/agente/${A}`)
    })
    expect(await screen.findByRole('list', { name: 'Anexos da próxima pergunta' })).toBeInTheDocument()
    expect(http.requests('DELETE /api/v1/agent/sessions/:id/files/:fid')).toHaveLength(0)
  })

  it('leaving A during a send with a file deletes nothing and the send completes with its file', async () => {
    const file = fixtures.agentFileInput()
    const held = gate()
    const http = mockAgent({
      'GET /api/v1/agent/sessions/:id': (_request, params) =>
        detail(params.id, params.id === A ? { pending_files: [file] } : {}),
      'POST /api/v1/agent/sessions/:id/messages': async () => {
        await held.opened
        return fixtures.agentTurn()
      },
    })
    const { router } = renderApp(`/agente/${A}`)
    expect(await screen.findByRole('list', { name: 'Anexos da próxima pergunta' })).toBeInTheDocument()
    await userEvent.type(await box(), 'pergunta de A')
    await send()
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions/:id/messages')).toHaveLength(1))
    await sidebar('Conversa B')
    await open('Conversa B')
    await waitFor(() => expect(router.state.location.pathname).toBe(`/agente/${B}`))
    await box()
    held.open()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(50)
    })
    expect(http.requests('DELETE /api/v1/agent/sessions/:id/files/:fid')).toHaveLength(0)
    const [request] = http.requests('POST /api/v1/agent/sessions/:id/messages')
    expect(new URL(request.url).pathname).toBe(`/api/v1/agent/sessions/${A}/messages`)
    expect(await request.json()).toEqual({ message: 'pergunta de A', attachments: [file.id] })
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
  })

  it('attaching while the conversation is being created is refused, as Send is', async () => {
    const held = gate()
    const http = mockAgent({
      'POST /api/v1/agent/sessions': async () => {
        await held.opened
        return { ...fixtures.agentSession(), id: CREATED }
      },
    })
    renderApp('/agente')
    await userEvent.type(await box(), 'primeira pergunta')
    await send()
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions')).toHaveLength(1))
    expect(screen.getByRole('button', { name: 'Anexar' })).toBeDisabled()
    await userEvent.upload(
      screen.getByLabelText('Arquivos para anexar'),
      new File(['%PDF-1.4'], 'ata.pdf', { type: 'application/pdf' }),
    )
    held.open()
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions/:id/messages')).toHaveLength(1))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(50)
    })
    expect(http.requests('POST /api/v1/agent/sessions')).toHaveLength(1)
    expect(http.requests('POST /api/v1/agent/sessions/:id/files')).toHaveLength(0)
  })

  it('attaching while an answer is being asked is refused, and works again once Send does', async () => {
    const held = gate()
    const http = mockAgent({
      'POST /api/v1/agent/sessions/:id/messages': async () => {
        await held.opened
        return fixtures.agentTurn()
      },
    })
    renderApp(`/agente/${A}`)
    await userEvent.type(await box(), 'pergunta')
    await send()
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions/:id/messages')).toHaveLength(1))
    expect(screen.getByRole('button', { name: 'Anexar' })).toBeDisabled()
    held.open()
    await waitFor(() => expect(screen.getByRole('button', { name: 'Anexar' })).toBeEnabled())
  })

  it('opening B during the creation and coming back to the new screen: the page goes to the created conversation with the text, on Send', async () => {
    const held = gate()
    const http = mockAgent({
      'POST /api/v1/agent/sessions': async () => {
        await held.opened
        return { ...fixtures.agentSession(), id: CREATED }
      },
      'POST /api/v1/agent/sessions/:id/messages': () =>
        problem('rate_limited', 429, { detail: 'Já há 2 perguntas em andamento.' }),
    })
    const { router } = renderApp('/agente')
    await userEvent.type(await box(), 'primeira pergunta')
    await send()
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions')).toHaveLength(1))
    await sidebar('Conversa B')
    await open('Conversa B')
    await waitFor(() => expect(router.state.location.pathname).toBe(`/agente/${B}`))
    await act(async () => {
      await router.navigate('/agente')
    })
    await box()
    held.open()
    await waitFor(() => expect(router.state.location.pathname).toBe(`/agente/${CREATED}`))
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions/:id/messages')).toHaveLength(1))
    expect((await box()).value).toBe('primeira pergunta')
  })

  it('opening B during the creation and coming back to the new screen: the page goes to the created conversation with the text, on attach', async () => {
    const held = gate()
    const http = mockAgent({
      'POST /api/v1/agent/sessions': async () => {
        await held.opened
        return { ...fixtures.agentSession(), id: CREATED }
      },
    })
    const { router } = renderApp('/agente')
    await userEvent.type(await box(), 'texto antes do arquivo')
    await userEvent.upload(
      screen.getByLabelText('Arquivos para anexar'),
      new File(['%PDF-1.4'], 'ata.pdf', { type: 'application/pdf' }),
    )
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions')).toHaveLength(1))
    await sidebar('Conversa B')
    await open('Conversa B')
    await waitFor(() => expect(router.state.location.pathname).toBe(`/agente/${B}`))
    await act(async () => {
      await router.navigate('/agente')
    })
    await box()
    held.open()
    await waitFor(() => expect(router.state.location.pathname).toBe(`/agente/${CREATED}`))
    expect((await box()).value).toBe('texto antes do arquivo')
  })

  it('leaving the Agent page during the creation: the question is still sent to the created conversation and the page stays where the person went', async () => {
    const held = gate()
    const http = mockAgent({
      'POST /api/v1/agent/sessions': async () => {
        await held.opened
        return { ...fixtures.agentSession(), id: CREATED }
      },
    })
    const { router } = renderApp('/agente')
    await userEvent.type(await box(), 'primeira pergunta')
    await send()
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions')).toHaveLength(1))
    await act(async () => {
      await router.navigate('/agente/conversas')
    })
    await screen.findByRole('heading', { level: 1 })
    expect(screen.queryByRole('textbox', { name: 'Pergunta' })).not.toBeInTheDocument()
    held.open()
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions/:id/messages')).toHaveLength(1))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(50)
    })
    expect(router.state.location.pathname).toBe('/agente/conversas')
  })

  it('an answer arriving while the person types leaves the typed text', async () => {
    const running = { ...fixtures.agentTurn().answer, status: 'running' as const }
    let polls = 0
    mockAgent({
      'GET /api/v1/agent/sessions/:id': (_request, params) =>
        detail(params.id, { messages: [fixtures.agentTurn().question, running] }),
      'GET /api/v1/agent/sessions/:id/messages/:mid': () => (polls++ < 2 ? running : fixtures.agentMessageDone()),
    })
    renderApp(`/agente/${A}`)
    expect(await screen.findByLabelText('Trabalhando na resposta')).toBeInTheDocument()
    await userEvent.type(await box(), 'rascunho')
    await act(async () => {
      await vi.advanceTimersByTimeAsync(AGENT_POLL_MS + 100)
    })
    expect(await screen.findByText(/prazos são/)).toBeInTheDocument()
    expect((await box()).value).toBe('rascunho')
  })
})
