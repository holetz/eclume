// What is in hand in an Agent conversation belongs to the conversation, not to the page that is mounted
// (holetz/eclume#749): leaving, returning, opening another one or signing out while a conversation is created, a
// question is sent or a file goes up. Through the real shell, page, route and sidebar.
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { endAccountEpoch } from '../../api/client'
import { handlePreloadError } from '../../app/chunkReload'
import { clearLateNotices } from '../../app/lateNotice'
import { ME_KEY } from '../../app/session'
import { fixtures } from '../../test/fixtures'
import { empty, mockFetch, problem } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'
import { NEW, workOf } from './work'

// A page whose chunk is still on its way when the person opens it: the Agent stays on the screen meanwhile.
const slowChunk = vi.hoisted(() => {
  let arrive!: () => void
  const arrived = new Promise<void>((resolve) => (arrive = resolve))
  return { arrived, arrive: () => arrive() }
})
vi.mock('../tags/TagsPage', async () => {
  await slowChunk.arrived
  return { TagsPage: () => <h1>Página lenta</h1> }
})

beforeAll(() => preloadRoute('/agente', '/agente/conversas', '/ajuda', '/entrar'))

beforeEach(() => vi.useFakeTimers({ shouldAdvanceTime: true }))
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  window.sessionStorage.clear()
  // Each test is a tab of its own: what the last one left in this module's memory ends with its session.
  endAccountEpoch()
  clearLateNotices()
})

const A = fixtures.agentSession().id
const B = '01928f3a-1c00-7a00-8000-000000000a02'
const CREATED = '01928f3a-1c00-7a00-8000-000000000a03'
const CREATE = 'POST /api/v1/agent/sessions'
const ASK = 'POST /api/v1/agent/sessions/:id/messages'
const FILES = 'POST /api/v1/agent/sessions/:id/files'
const sessions = [
  { ...fixtures.agentSession(), id: A, title: 'Conversa A' },
  { ...fixtures.agentSession(), id: B, title: 'Conversa B' },
]

function gate() {
  let open!: () => void
  const opened = new Promise<void>((resolve) => (open = resolve))
  return { opened, open }
}

function mockAgent(extra: Parameters<typeof mockFetch>[0] = {}) {
  return mockFetch({
    'GET /api/v1/me': () => fixtures.me(),
    'GET /api/v1/agent/sessions': () => ({ items: sessions, next_cursor: null }),
    [CREATE]: () => ({ ...fixtures.agentSession(), id: CREATED, title: '' }),
    'GET /api/v1/agent/sessions/:id': (_request, params) => ({
      ...(sessions.find((session) => session.id === params.id) ?? { ...fixtures.agentSession(), id: params.id, title: '' }),
      messages: [],
      pending_files: [],
    }),
    [ASK]: () => fixtures.agentTurn(),
    'GET /api/v1/agent/sessions/:id/messages/:mid': () => fixtures.agentMessageDone(),
    [FILES]: (_request, params) => ({ ...fixtures.agentFileInput(), session_id: params.id }),
    'GET /api/v1/agent/skills': () => ({ items: [{ id: 'ata', name: 'ata', enabled: true }] }),
    'POST /api/v1/auth/logout': () => empty(),
    ...extra,
  })
}

/** A creation held until `open`. */
function heldCreation(answer: () => unknown = () => ({ ...fixtures.agentSession(), id: CREATED, title: '' })) {
  const held = gate()
  return {
    open: held.open,
    [CREATE]: async () => {
      await held.opened
      return answer()
    },
  }
}

const tooMany = () => problem('rate_limited', 429, { detail: 'Já há 2 perguntas em andamento.' })
const box = () => screen.findByRole('textbox', { name: 'Pergunta' }) as Promise<HTMLTextAreaElement>
const sendButton = () => screen.getByRole('button', { name: 'Enviar' })
const pick = (...names: string[]) =>
  userEvent.upload(
    screen.getByLabelText('Arquivos para anexar'),
    names.map((name) => new File(['texto'], name, { type: 'text/plain' })),
  )
type Router = ReturnType<typeof renderApp>['router']
const go = (router: Router, path: string) => act(async () => void (await router.navigate(path)))
const leave = async (router: Router) => {
  await go(router, '/ajuda')
  await waitFor(() => expect(screen.queryByRole('textbox', { name: 'Pergunta' })).not.toBeInTheDocument())
}
const settle = () => act(async () => void (await vi.advanceTimersByTimeAsync(50)))

describe('leaving the Agent while a conversation is created', () => {
  it('nobody is moved from the page they went to, and a question that then fails is told there and kept in its conversation', async () => {
    const { open, ...held } = heldCreation()
    const http = mockAgent({ ...held, [ASK]: tooMany })
    const { router } = renderApp('/agente')
    await userEvent.type(await box(), 'primeira pergunta')
    await userEvent.click(sendButton())
    await waitFor(() => expect(http.requests(CREATE)).toHaveLength(1))
    await leave(router)
    open()
    await waitFor(() => expect(http.requests(ASK)).toHaveLength(1))
    await settle()
    expect(router.state.location.pathname).toBe('/ajuda')
    expect(await screen.findByRole('alert')).toHaveTextContent(/pergunta ao Agente não foi enviada/)

    await go(router, `/agente/${CREATED}`)
    expect((await box()).value).toBe('primeira pergunta')
    expect(screen.getAllByRole('alert').some((alert) => /Muitas requisições seguidas/.test(alert.textContent))).toBe(true)
    expect(sendButton()).toBeEnabled()
    // The new-conversation screen is free again.
    await go(router, '/agente')
    await waitFor(async () => expect((await box()).value).toBe(''))
  })

  it('a question that is sent while the person is elsewhere moves nobody and says nothing', async () => {
    const { open, ...held } = heldCreation()
    const http = mockAgent(held)
    const { router } = renderApp('/agente')
    await userEvent.type(await box(), 'primeira pergunta')
    await userEvent.click(sendButton())
    await waitFor(() => expect(http.requests(CREATE)).toHaveLength(1))
    await leave(router)
    open()
    await waitFor(() => expect(http.requests(ASK)).toHaveLength(1))
    await settle()
    expect(router.state.location.pathname).toBe('/ajuda')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    await go(router, '/agente')
    expect((await box()).value).toBe('')
  })

  it('returning before it ends finds the question on its way: it cannot be sent again, and one conversation is made', async () => {
    const { open, ...held } = heldCreation()
    const http = mockAgent(held)
    const { router } = renderApp('/agente')
    await userEvent.type(await box(), 'primeira pergunta')
    await userEvent.click(sendButton())
    await waitFor(() => expect(http.requests(CREATE)).toHaveLength(1))
    await leave(router)
    await go(router, '/agente')
    const field = await box()
    // The person's second try: the same question again, whatever the box shows.
    if (field.value === '') await userEvent.type(field, 'primeira pergunta')
    await userEvent.type(field, '{Control>}{Enter}{/Control}')
    await userEvent.click(sendButton())
    open()
    await waitFor(() => expect(router.state.location.pathname).toBe(`/agente/${CREATED}`))
    await settle()
    expect(http.requests(CREATE)).toHaveLength(1)
    expect(http.requests(ASK)).toHaveLength(1)
    expect((await box()).value).toBe('')
  })

  it('what is typed after returning stays with the conversation when the page goes to it', async () => {
    const { open, ...held } = heldCreation()
    const http = mockAgent(held)
    const { router } = renderApp('/agente')
    await userEvent.type(await box(), 'primeira pergunta')
    await userEvent.click(sendButton())
    await waitFor(() => expect(http.requests(CREATE)).toHaveLength(1))
    await leave(router)
    await go(router, '/agente')
    await userEvent.clear(await box())
    await userEvent.type(await box(), 'segunda pergunta')
    open()
    await waitFor(() => expect(router.state.location.pathname).toBe(`/agente/${CREATED}`))
    await settle()
    expect((await box()).value).toBe('segunda pergunta')
    expect(await http.requests(ASK)[0].json()).toEqual({ message: 'primeira pergunta', attachments: [] })
  })

  it('a creation that fails while the person is elsewhere keeps the question on the new screen, with the error', async () => {
    const { open, ...held } = heldCreation(tooMany)
    const http = mockAgent(held)
    const { router } = renderApp('/agente')
    await userEvent.type(await box(), 'primeira pergunta')
    await userEvent.click(sendButton())
    await waitFor(() => expect(http.requests(CREATE)).toHaveLength(1))
    await leave(router)
    open()
    expect(await screen.findByRole('alert')).toHaveTextContent(/não foi enviada/)
    await userEvent.click(screen.getByRole('button', { name: 'Dispensar' }))
    await go(router, '/agente')
    expect((await box()).value).toBe('primeira pergunta')
    expect(await screen.findByRole('alert')).toHaveTextContent(/Muitas requisições seguidas/)
    expect(sendButton()).toBeEnabled()
    expect(http.requests(ASK)).toHaveLength(0)
  })

  it('the page chosen wins even while its code is still loading', async () => {
    const { open, ...held } = heldCreation()
    const http = mockAgent(held)
    const { router } = renderApp('/agente')
    await userEvent.type(await box(), 'primeira pergunta')
    await userEvent.click(sendButton())
    await waitFor(() => expect(http.requests(CREATE)).toHaveLength(1))
    await go(router, '/tags')
    // Still on the screen: the chunk of the page chosen has not arrived.
    expect(screen.getByRole('textbox', { name: 'Pergunta' })).toBeInTheDocument()
    open()
    await waitFor(() => expect(http.requests(ASK)).toHaveLength(1))
    await settle()
    expect(router.state.location.pathname).toBe('/tags')
    slowChunk.arrive()
    expect(await screen.findByRole('heading', { name: 'Página lenta' })).toBeInTheDocument()
  })

  it('signing out ends it: the question is not sent and nothing is left for whoever enters next', async () => {
    const { open, ...held } = heldCreation()
    const http = mockAgent(held)
    const { router, client } = renderApp('/agente')
    await userEvent.type(await box(), 'primeira pergunta')
    await userEvent.click(sendButton())
    await waitFor(() => expect(http.requests(CREATE)).toHaveLength(1))
    await userEvent.click(screen.getByRole('button', { name: 'Sair' }))
    await screen.findByLabelText('E-mail')
    open()
    await settle()
    expect(http.requests(ASK)).toHaveLength(0)
    expect(router.state.location.pathname).toBe('/entrar')
    act(() => client.setQueryData(ME_KEY, fixtures.me()))
    await go(router, '/agente')
    expect((await box()).value).toBe('')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })
})

describe('the end of the session', () => {
  it.each([
    ['signing out', async () => userEvent.click(screen.getByRole('button', { name: 'Sair' }))],
    ['a session that expired', async (client: ReturnType<typeof renderApp>['client']) => {
      vi.stubGlobal('fetch', vi.fn(async () => problem('unauthorized', 401)))
      await act(async () => void (await client.refetchQueries({ queryKey: ['agent', 'sessions'] })))
    }],
  ])('%s empties what was in hand right away, and what ends later puts nothing back', async (_name, end) => {
    const held = gate()
    const http = mockAgent({
      [FILES]: async () => {
        await held.opened
        return tooMany()
      },
    })
    const { router, client } = renderApp('/agente')
    await userEvent.type(await box(), 'texto da tela nova')
    await go(router, `/agente/${A}`)
    await waitFor(async () => expect((await box()).value).toBe(''))
    await userEvent.type(await box(), 'texto de A')
    await pick('ata.txt')
    await waitFor(() => expect(http.requests(FILES)).toHaveLength(1))
    // What the tab holds in memory, with no page of the Agent opened again.
    const work = workOf(client)
    expect(work.get(NEW).text).toBe('texto da tela nova')
    await end(client)
    await screen.findByLabelText('E-mail')
    expect([work.has(NEW), work.has(A)]).toEqual([false, false])
    held.open()
    await settle()
    expect([work.has(NEW), work.has(A)]).toEqual([false, false])
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })
})

describe('a failure with the new-conversation screen on show', () => {
  it('a first question that fails after the person came back to an empty screen is told once, and kept in its conversation', async () => {
    const { open, ...held } = heldCreation()
    const answer = gate()
    const http = mockAgent({
      ...held,
      [ASK]: async () => {
        await answer.opened
        return tooMany()
      },
    })
    const { router } = renderApp('/agente')
    await userEvent.type(await box(), 'primeira pergunta')
    await userEvent.click(sendButton())
    await waitFor(() => expect(http.requests(CREATE)).toHaveLength(1))
    await leave(router)
    open()
    await waitFor(() => expect(http.requests(ASK)).toHaveLength(1))
    await go(router, '/agente')
    expect((await box()).value).toBe('')
    answer.open()
    expect(await screen.findByRole('alert')).toHaveTextContent('Uma pergunta ao Agente não foi enviada, em “Conversa sem título”.')
    expect(router.state.location.pathname).toBe('/agente')
    await go(router, `/agente/${CREATED}`)
    expect((await box()).value).toBe('primeira pergunta')
  })

  it('so is a file of another conversation, while a failure of this screen shows only in its composer', async () => {
    const held = gate()
    const http = mockAgent({
      [FILES]: async () => {
        await held.opened
        return tooMany()
      },
      [CREATE]: tooMany,
    })
    const { router } = renderApp(`/agente/${A}`)
    await screen.findByRole('heading', { level: 1, name: 'Conversa A' })
    await pick('ata.txt')
    await waitFor(() => expect(http.requests(FILES)).toHaveLength(1))
    await go(router, '/agente')
    await screen.findByRole('heading', { level: 1, name: 'Nova conversa' })
    held.open()
    expect(await screen.findByRole('alert')).toHaveTextContent(/ata\.txt.*Conversa A/)
    await userEvent.click(screen.getByRole('button', { name: 'Dispensar' }))
    await userEvent.type(await box(), 'primeira pergunta')
    await userEvent.click(sendButton())
    expect(await screen.findByRole('alert')).toHaveTextContent(/Muitas requisições seguidas/)
    expect(screen.queryByRole('button', { name: 'Dispensar' })).not.toBeInTheDocument()
  })
})

describe('files', () => {
  it('an upload that fails after another conversation was opened is told in its own conversation only', async () => {
    const held = gate()
    const http = mockAgent({
      [FILES]: async () => {
        await held.opened
        return tooMany()
      },
    })
    const { router } = renderApp(`/agente/${A}`)
    await box()
    await pick('ata.txt')
    await waitFor(() => expect(http.requests(FILES)).toHaveLength(1))
    await go(router, `/agente/${B}`)
    await waitFor(() => expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Conversa B'))
    const free = screen.queryByRole('button', { name: 'Anexar' })
    held.open()
    await settle()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    await go(router, `/agente/${A}`)
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('ata.txt')
    expect(alert).toHaveTextContent(/Muitas requisições seguidas/)
    // And again after one more visit to B: it goes with the next try, not with the route.
    await go(router, `/agente/${B}`)
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
    await go(router, `/agente/${A}`)
    expect(await screen.findByRole('alert')).toHaveTextContent('ata.txt')
    // B was free while A's file went up.
    expect(free).toBeEnabled()
  })

  it('names every file that did not go up', async () => {
    let tries = 0
    const http = mockAgent({
      [FILES]: (_request, params) => (++tries === 2 ? tooMany() : { ...fixtures.agentFileInput(), session_id: params.id }),
    })
    renderApp(`/agente/${A}`)
    await box()
    await pick('um.txt', 'dois.txt', 'tres.txt')
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('dois.txt, tres.txt')
    expect(alert).not.toHaveTextContent('um.txt')
    expect(http.requests(FILES)).toHaveLength(2)
    expect(screen.getByRole('button', { name: 'Anexar' })).toBeEnabled()
  })

  it('an upload that fails with the Agent left is told by the shell, and in its conversation', async () => {
    const held = gate()
    const http = mockAgent({
      [FILES]: async () => {
        await held.opened
        return tooMany()
      },
    })
    const { router } = renderApp(`/agente/${A}`)
    await screen.findByRole('heading', { level: 1, name: 'Conversa A' })
    await pick('ata.txt')
    await waitFor(() => expect(http.requests(FILES)).toHaveLength(1))
    await leave(router)
    held.open()
    expect(await screen.findByRole('alert')).toHaveTextContent(/ata\.txt.*Conversa A/)
    await userEvent.click(screen.getByRole('button', { name: 'Dispensar' }))
    await go(router, `/agente/${A}`)
    expect(await screen.findByRole('alert')).toHaveTextContent('ata.txt')
  })

  it('the first file and then Send, before the conversation exists, make one conversation', async () => {
    const { open, ...held } = heldCreation()
    const http = mockAgent(held)
    const { router } = renderApp('/agente')
    await userEvent.type(await box(), 'o que diz a ata?')
    await pick('ata.txt')
    await waitFor(() => expect(http.requests(CREATE)).toHaveLength(1))
    await userEvent.click(sendButton())
    open()
    await waitFor(() => expect(http.requests(FILES)).toHaveLength(1))
    await waitFor(() => expect(router.state.location.pathname).toBe(`/agente/${CREATED}`))
    await settle()
    expect(http.requests(CREATE)).toHaveLength(1)
    expect((await box()).value).toBe('o que diz a ata?')
    expect(sendButton()).toBeEnabled()
    await userEvent.click(sendButton())
    await waitFor(() => expect(http.requests(ASK)).toHaveLength(1))
    expect((await http.requests(ASK)[0].json()).attachments).toHaveLength(1)
  })
})

describe('what is typed', () => {
  it('is back after a visit to another page, with its skill, in the conversation it was typed in', async () => {
    mockAgent()
    const { router } = renderApp(`/agente/${A}`)
    await userEvent.type(await box(), 'rascunho de A')
    await userEvent.selectOptions(await screen.findByRole('combobox', { name: 'Habilidade' }), 'ata')
    await leave(router)
    await go(router, `/agente/${B}`)
    expect((await box()).value).toBe('')
    expect(await screen.findByRole('combobox', { name: 'Habilidade' })).toHaveValue('')
    await go(router, `/agente/${A}`)
    await waitFor(async () => expect((await box()).value).toBe('rascunho de A'))
    expect(screen.getByRole('combobox', { name: 'Habilidade' })).toHaveValue('ata')
  })

  it('is not lost to the reload the app makes by itself when a chunk fails', async () => {
    mockAgent()
    const { router } = renderApp(`/agente/${A}`)
    await userEvent.type(await box(), 'rascunho de A')
    await leave(router)
    const reload = vi.fn()
    handlePreloadError(new Event('vite:preloadError', { cancelable: true }), 120_000, reload)
    expect(reload).not.toHaveBeenCalled()
    await go(router, `/agente/${A}`)
    await userEvent.clear(await box())
    await leave(router)
    handlePreloadError(new Event('vite:preloadError', { cancelable: true }), 120_000, reload)
    expect(reload).toHaveBeenCalledTimes(1)
  })

  it('and a send on its way in one conversation does not hold another one', async () => {
    const held = gate()
    const http = mockAgent({
      [ASK]: async (_request, params) => {
        if (params.id === A) await held.opened
        return fixtures.agentTurn()
      },
    })
    const { router } = renderApp(`/agente/${A}`)
    await userEvent.type(await box(), 'pergunta de A')
    await userEvent.click(sendButton())
    await waitFor(() => expect(http.requests(ASK)).toHaveLength(1))
    // Left and returned: still on its way, so not sent again.
    await leave(router)
    await go(router, `/agente/${A}`)
    expect((await box()).value).toBe('pergunta de A')
    expect(sendButton()).toBeDisabled()
    await go(router, `/agente/${B}`)
    await waitFor(async () => expect((await box()).value).toBe(''))
    await userEvent.type(await box(), 'pergunta de B')
    await userEvent.click(sendButton())
    await waitFor(() => expect(http.requests(ASK)).toHaveLength(2))
    held.open()
    await settle()
    await go(router, `/agente/${A}`)
    await waitFor(async () => expect((await box()).value).toBe(''))
    expect(sendButton()).toBeDisabled()
  })

  it('goes with its conversation when that one is deleted', async () => {
    const held = gate()
    const http = mockAgent({
      [ASK]: async () => {
        await held.opened
        return tooMany()
      },
      'DELETE /api/v1/agent/sessions/:id': () => empty(),
    })
    const { router } = renderApp(`/agente/${A}`)
    await userEvent.type(await box(), 'pergunta de A')
    await userEvent.click(sendButton())
    await waitFor(() => expect(http.requests(ASK)).toHaveLength(1))
    await go(router, '/agente/conversas')
    await userEvent.click(await screen.findByRole('button', { name: /Excluir.*Conversa A/ }))
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Excluir' }))
    await waitFor(() => expect(http.requests('DELETE /api/v1/agent/sessions/:id')).toHaveLength(1))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    held.open()
    await settle()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('is each tab\'s own: a conversation being created in one does not hold the other', async () => {
    const { open, ...held } = heldCreation()
    const http = mockAgent(held)
    const one = within(renderApp('/agente').container)
    const two = within(renderApp('/agente').container)
    await userEvent.type(await one.findByRole('textbox', { name: 'Pergunta' }), 'na primeira aba')
    await userEvent.click(one.getByRole('button', { name: 'Enviar' }))
    await waitFor(() => expect(http.requests(CREATE)).toHaveLength(1))
    const other = await two.findByRole('textbox', { name: 'Pergunta' })
    expect(other).toHaveValue('')
    await userEvent.type(other, 'na segunda aba')
    expect(two.getByRole('button', { name: 'Enviar' })).toBeEnabled()
    open()
    await settle()
    expect(other).toHaveValue('na segunda aba')
  })
})
