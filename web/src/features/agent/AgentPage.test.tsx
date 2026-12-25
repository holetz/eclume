import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { loadLocale, setLocale } from '../../i18n'
import { fixtures } from '../../test/fixtures'
import { empty, mockFetch, problem } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'
import { AGENT_POLL_MS } from './agent'

beforeAll(() => Promise.all([preloadRoute('/agente'), loadLocale('en')]))

beforeEach(() => vi.useFakeTimers({ shouldAdvanceTime: true }))
afterEach(async () => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  await setLocale('pt-BR')
})

const advance = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms))

const SESSION = fixtures.agentSession().id

function emptyDetail() {
  return { ...fixtures.agentSession(), messages: [], pending_files: [] }
}

function mockAgent(extra: Parameters<typeof mockFetch>[0] = {}) {
  return mockFetch({
    'GET /api/v1/me': () => fixtures.me(),
    'GET /api/v1/agent/sessions': () => ({ items: [fixtures.agentSession()], next_cursor: null }),
    'POST /api/v1/agent/sessions': () => fixtures.agentSession(),
    'GET /api/v1/agent/sessions/:id': () => emptyDetail(),
    'POST /api/v1/agent/sessions/:id/messages': () => fixtures.agentTurn(),
    'GET /api/v1/agent/sessions/:id/messages/:mid': () => fixtures.agentMessageDone(),
    'POST /api/v1/agent/sessions/:id/files': () => fixtures.agentFileInput(),
    'DELETE /api/v1/agent/sessions/:id/files/:fid': () => empty(),
    'GET /api/v1/agent/skills': () => ({ items: [] }),
    ...extra,
  })
}

async function ask(text: string) {
  await userEvent.type(await screen.findByRole('textbox', { name: 'Pergunta' }), text)
  await userEvent.click(screen.getByRole('button', { name: 'Enviar' }))
}

describe('Agent', () => {
  it('reads in English when the account chose English', async () => {
    const me = fixtures.me()
    mockAgent({ 'GET /api/v1/me': () => ({ ...me, user: { ...me.user, locale: 'en' } }) })
    renderApp('/agente')
    expect(await screen.findByRole('heading', { level: 1, name: 'New conversation' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Which decisions were made/ })).toBeInTheDocument()
    const recent = screen.getByRole('navigation', { name: 'Recent conversations' })
    expect(await within(recent).findByRole('link', { name: 'Untitled conversation' })).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: 'Question' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Send' })).toBeInTheDocument()
  })

  it('opens the new conversation with examples and the recent conversations beside it', async () => {
    mockAgent()
    renderApp('/agente')
    expect(await screen.findByRole('heading', { level: 1, name: 'Nova conversa' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Quais decisões foram tomadas/ })).toBeInTheDocument()
    const recent = screen.getByRole('navigation', { name: 'Conversas recentes' })
    expect(await within(recent).findByRole('link', { name: 'Conversa sem título' })).toHaveAttribute(
      'href',
      `/agente/${SESSION}`,
    )
    expect(within(recent).getByRole('link', { name: 'Todas as conversas' })).toHaveAttribute('href', '/agente/conversas')
  })

  it('the old /perguntas route leads to the Agent', async () => {
    mockAgent()
    renderApp('/perguntas')
    expect(await screen.findByRole('heading', { level: 1, name: 'Nova conversa' })).toBeInTheDocument()
  })

  it('the first question opens the conversation, waits for the answer and shows the generated file and the sources', async () => {
    const running = { ...fixtures.agentTurn().answer, status: 'running' as const }
    let polls = 0
    const http = mockAgent({
      'GET /api/v1/agent/sessions/:id/messages/:mid': () => (polls++ === 0 ? running : fixtures.agentMessageDone()),
    })
    renderApp('/agente')
    await ask('Liste os prazos da ata e do kickoff numa tabela.')

    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions')).toHaveLength(1))
    expect(await http.requests('POST /api/v1/agent/sessions/:id/messages')[0].json()).toEqual({
      message: 'Liste os prazos da ata e do kickoff numa tabela.',
      attachments: [],
    })
    const log = await screen.findByRole('log', { name: 'Conversa' })
    expect(await within(log).findByText('Liste os prazos da ata e do kickoff numa tabela.')).toBeInTheDocument()

    await advance(AGENT_POLL_MS)
    await advance(AGENT_POLL_MS)
    expect(await within(log).findByText(/Preparei a tabela/)).toBeInTheDocument()
    const generated = within(log).getByRole('list', { name: 'Arquivos gerados' })
    const link = within(generated).getByRole('link', { name: 'prazos.csv' })
    expect(link).toHaveAttribute('href', '/api/v1/agent/files/01928f3a-1c00-7a00-8000-000000000a12/content')
    expect(link).toHaveAttribute('download', 'prazos.csv')
    const sources = within(log).getByRole('list', { name: 'Fontes' })
    expect(within(sources).getByRole('link', { name: 'Kickoff Serra Azul' })).toHaveAttribute(
      'href',
      '/gravacoes/01928f3a-1c00-7a00-8000-000000000201',
    )
    expect(within(log).getByText('Fez 3 consultas')).toBeInTheDocument()
  })

  it('resumes a saved conversation with its history and attachments', async () => {
    mockAgent({ 'GET /api/v1/agent/sessions/:id': () => fixtures.agentSessionDetail() })
    renderApp(`/agente/${SESSION}`)
    expect(
      await screen.findByRole('heading', { level: 1, name: 'Liste os prazos da ata e do kickoff numa tabela.' }),
    ).toBeInTheDocument()
    const log = screen.getByRole('log', { name: 'Conversa' })
    const attached = within(log).getByRole('list', { name: 'Anexos' })
    expect(within(attached).getByRole('link', { name: 'ata-kickoff.pdf' })).toBeInTheDocument()
    expect(await within(log).findByRole('link', { name: 'prazos.csv' })).toBeInTheDocument()
  })

  it('keeps the whole long title in the heading and the sidebar link for assistive technology', async () => {
    const longTitle = 'Titulo sintetico muito longo '.repeat(4).trim()
    const detail = { ...fixtures.agentSessionDetail(), title: longTitle }
    mockAgent({
      'GET /api/v1/agent/sessions': () => ({ items: [{ ...fixtures.agentSession(), title: longTitle }], next_cursor: null }),
      'GET /api/v1/agent/sessions/:id': () => detail,
    })
    renderApp(`/agente/${SESSION}`)
    expect(await screen.findByRole('heading', { level: 1, name: longTitle })).toBeInTheDocument()
    const recent = screen.getByRole('navigation', { name: 'Conversas recentes' })
    expect(await within(recent).findByRole('link', { name: longTitle })).toBeInTheDocument()
  })

  it('attaches a file, shows it before sending and sends it along with the question', async () => {
    const http = mockAgent()
    renderApp(`/agente/${SESSION}`)
    const picker = await screen.findByLabelText('Arquivos para anexar')
    await userEvent.upload(picker, new File(['%PDF-1.4'], 'ata-kickoff.pdf', { type: 'application/pdf' }))

    const next = await screen.findByRole('list', { name: 'Anexos da próxima pergunta' })
    expect(within(next).getByRole('link', { name: 'ata-kickoff.pdf' })).toBeInTheDocument()
    const form = http.requests('POST /api/v1/agent/sessions/:id/files')[0]
    // The FormData the mock reads back comes from another realm (Node's File, not jsdom's): check the content.
    expect((await form.formData()).get('file')).toMatchObject({ size: 8, type: 'application/pdf' })

    await ask('Resuma a ata')
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions/:id/messages')).toHaveLength(1))
    expect(await http.requests('POST /api/v1/agent/sessions/:id/messages')[0].json()).toEqual({
      message: 'Resuma a ata',
      attachments: ['01928f3a-1c00-7a00-8000-000000000a11'],
    })
    await waitFor(() => expect(screen.queryByRole('list', { name: 'Anexos da próxima pergunta' })).not.toBeInTheDocument())
  })

  it('removes an attachment before sending', async () => {
    const http = mockAgent({
      'GET /api/v1/agent/sessions/:id': () => ({ ...emptyDetail(), pending_files: [fixtures.agentFileInput()] }),
    })
    renderApp(`/agente/${SESSION}`)
    await userEvent.click(await screen.findByRole('button', { name: 'Tirar ata-kickoff.pdf' }))
    await waitFor(() => expect(http.requests('DELETE /api/v1/agent/sessions/:id/files/:fid')).toHaveLength(1))
    await waitFor(() => expect(screen.queryByRole('list', { name: 'Anexos da próxima pergunta' })).not.toBeInTheDocument())
  })

  it('rejects a file that is too large without sending', async () => {
    const http = mockAgent()
    renderApp(`/agente/${SESSION}`)
    const big = new File(['x'], 'enorme.pdf', { type: 'application/pdf' })
    Object.defineProperty(big, 'size', { value: 11 * 1024 * 1024 })
    await userEvent.upload(await screen.findByLabelText('Arquivos para anexar'), big)
    expect(await screen.findByRole('alert')).toHaveTextContent('enorme.pdf passa de 10 MB.')
    expect(http.requests('POST /api/v1/agent/sessions/:id/files')).toHaveLength(0)
  })

  it('shows the server rejecting the file type', async () => {
    mockAgent({
      'POST /api/v1/agent/sessions/:id/files': () =>
        problem('unsupported_media_type', 415, { detail: 'Tipo não aceito. Anexe .txt, .md, .csv, .pdf, .docx.' }),
    })
    renderApp(`/agente/${SESSION}`)
    // The field's `accept` would filter a .png before sending: the rejection here is the server's.
    await userEvent.upload(
      await screen.findByLabelText('Arquivos para anexar'),
      new File(['x'], 'foto.pdf', { type: 'application/pdf' }),
    )
    expect(await screen.findByRole('alert')).toBeInTheDocument()
  })

  it('explains the missing model and allows a retry', async () => {
    const failed = {
      ...fixtures.agentTurn().answer,
      status: 'failed' as const,
      error: { code: 'no_provider', message: 'Nenhum provider habilitado para o chat.' },
    }
    const http = mockAgent({ 'GET /api/v1/agent/sessions/:id/messages/:mid': () => failed })
    renderApp(`/agente/${SESSION}`)
    await ask('Algo?')
    expect(await screen.findByText(/ainda não tem um modelo configurado/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Tentar de novo' }))
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions/:id/messages')).toHaveLength(2))
  })

  it('shows the limit on open questions', async () => {
    mockAgent({
      'POST /api/v1/agent/sessions/:id/messages': () =>
        problem('rate_limited', 429, { detail: 'Já há 2 perguntas em andamento.' }),
    })
    renderApp(`/agente/${SESSION}`)
    await ask('Muitas')
    expect(await screen.findByRole('alert')).toHaveTextContent(/Muitas requisições seguidas/)
  })

  it('warns when the conversation no longer exists', async () => {
    mockAgent({ 'GET /api/v1/agent/sessions/:id': () => problem('not_found', 404) })
    renderApp(`/agente/${SESSION}`)
    expect(await screen.findByText(/Esta conversa não existe mais/)).toBeInTheDocument()
  })

  it('picks the skill in the selector and shows its name on the question', async () => {
    const skill = {
      id: '01928f3a-1c00-7a00-8000-000000000b01',
      name: 'ata',
      description: 'Escreve a ata.',
      instructions: 'Decisões e prazos.',
      allowed_tools: null,
      enabled: true,
      created_at: '2026-10-05T13:00:00Z',
      updated_at: '2026-10-05T13:00:00Z',
    }
    const turn = fixtures.agentTurn()
    const http = mockAgent({
      'GET /api/v1/agent/skills': () => ({ items: [skill, { ...skill, id: 'off', name: 'rascunho', enabled: false }] }),
      'POST /api/v1/agent/sessions/:id/messages': () => ({ ...turn, question: { ...turn.question, skill: 'ata' } }),
    })
    renderApp(`/agente/${SESSION}`)
    const picker = await screen.findByRole('combobox', { name: 'Habilidade' })
    expect(within(picker).queryByRole('option', { name: '/rascunho' })).not.toBeInTheDocument()
    await userEvent.selectOptions(picker, '/ata')
    await ask('Faça a ata do kickoff')
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions/:id/messages')).toHaveLength(1))
    expect(await http.requests('POST /api/v1/agent/sessions/:id/messages')[0].json()).toEqual({
      message: 'Faça a ata do kickoff',
      attachments: [],
      skill: 'ata',
    })
    const log = screen.getByRole('log', { name: 'Conversa' })
    expect(await within(log).findByText('/ata')).toBeInTheDocument()
  })

  it('with /name typed, the text goes as is and the selector sends no skill', async () => {
    const http = mockAgent()
    renderApp(`/agente/${SESSION}`)
    await ask('/ata do kickoff')
    await waitFor(() => expect(http.requests('POST /api/v1/agent/sessions/:id/messages')).toHaveLength(1))
    expect(await http.requests('POST /api/v1/agent/sessions/:id/messages')[0].json()).toEqual({
      message: '/ata do kickoff',
      attachments: [],
    })
  })

  it('shows the proposed action card and confirms', async () => {
    const proposed = fixtures.agentActionProposed()
    const answer = { ...fixtures.agentMessageDone(), actions: [proposed] }
    const done = {
      ...proposed,
      status: 'done',
      counts: { done: 2, skipped: 0, failed: 0, pending: 0 },
      targets: proposed.targets.map((target) => ({ ...target, result: { status: 'done' } })),
    }
    const http = mockAgent({
      'GET /api/v1/agent/sessions/:id': () => ({ ...emptyDetail(), messages: [answer] }),
      'POST /api/v1/agent/actions/:id/confirm': () => ({ ...proposed, status: 'queued' }),
      'GET /api/v1/agent/actions/:id': () => done,
    })
    renderApp(`/agente/${SESSION}`)
    const card = await screen.findByRole('region', { name: 'Ação proposta' })
    expect(card).toHaveTextContent('Nas tags de 2 gravações: aplicar "auditoria".')
    expect(card).toHaveTextContent('Aguardando a sua confirmação')
    const targets = within(card).getByRole('list', { name: 'Gravações afetadas' })
    expect(within(targets).getByRole('link', { name: 'Kickoff Aurora' })).toHaveAttribute(
      'href',
      `/gravacoes/${proposed.targets[0].recording_id}`,
    )
    expect(http.requests('POST /api/v1/agent/actions/:id/confirm')).toHaveLength(0)

    await userEvent.click(within(card).getByRole('button', { name: 'Confirmar' }))
    await waitFor(() => expect(http.requests('POST /api/v1/agent/actions/:id/confirm')).toHaveLength(1))
    await advance(AGENT_POLL_MS)
    expect(await within(card).findByText(/Concluída · 2 feita\(s\)/)).toBeInTheDocument()
    expect(within(card).queryByRole('button', { name: 'Confirmar' })).not.toBeInTheDocument()
  })

  it('discards the proposal without running it', async () => {
    const proposed = fixtures.agentActionProposed()
    const answer = { ...fixtures.agentMessageDone(), actions: [proposed] }
    const http = mockAgent({
      'GET /api/v1/agent/sessions/:id': () => ({ ...emptyDetail(), messages: [answer] }),
      'POST /api/v1/agent/actions/:id/cancel': () => ({ ...proposed, status: 'cancelled' }),
    })
    renderApp(`/agente/${SESSION}`)
    const card = await screen.findByRole('region', { name: 'Ação proposta' })
    await userEvent.click(within(card).getByRole('button', { name: 'Descartar' }))
    expect(await within(card).findByText('Descartada')).toBeInTheDocument()
    expect(http.requests('POST /api/v1/agent/actions/:id/confirm')).toHaveLength(0)
  })

  describe('a failed poll', () => {
    const running = { ...fixtures.agentTurn().answer, status: 'running' as const }

    it('keeps polling the answer through a 5xx and shows the finished answer', async () => {
      let polls = 0
      const http = mockAgent({
        'GET /api/v1/agent/sessions/:id/messages/:mid': () => {
          polls++
          if (polls === 1) return problem('internal_error', 502)
          return polls === 2 ? running : fixtures.agentMessageDone()
        },
      })
      renderApp('/agente')
      await ask('Liste os prazos da ata e do kickoff numa tabela.')
      const log = await screen.findByRole('log', { name: 'Conversa' })
      for (let i = 0; i < 4; i++) await advance(AGENT_POLL_MS)
      expect(await within(log).findByText(/Preparei a tabela/)).toBeInTheDocument()
      expect(http.requests('GET /api/v1/agent/sessions/:id/messages/:mid').length).toBeGreaterThanOrEqual(3)
    })

    it('keeps polling the answer through a network failure', async () => {
      let polls = 0
      mockAgent({
        'GET /api/v1/agent/sessions/:id/messages/:mid': () => {
          if (polls++ === 0) throw new TypeError('Failed to fetch')
          return fixtures.agentMessageDone()
        },
      })
      renderApp('/agente')
      await ask('Liste os prazos da ata e do kickoff numa tabela.')
      const log = await screen.findByRole('log', { name: 'Conversa' })
      for (let i = 0; i < 4; i++) await advance(AGENT_POLL_MS)
      expect(await within(log).findByText(/Preparei a tabela/)).toBeInTheDocument()
    })

    it('keeps the answer reading as in progress while a poll fails transiently', async () => {
      let polls = 0
      mockAgent({
        'GET /api/v1/agent/sessions/:id/messages/:mid': () => {
          polls++
          return polls < 5 ? problem('internal_error', 502) : fixtures.agentMessageDone()
        },
      })
      renderApp('/agente')
      await ask('Liste os prazos da ata e do kickoff numa tabela.')
      const log = await screen.findByRole('log', { name: 'Conversa' })
      for (let i = 0; i < 2; i++) await advance(AGENT_POLL_MS)
      expect(polls).toBeGreaterThanOrEqual(2)
      expect(within(log).getByLabelText('Trabalhando na resposta')).toBeInTheDocument()
      expect(within(log).queryByRole('alert')).not.toBeInTheDocument()
      for (let i = 0; i < 6; i++) await advance(AGENT_POLL_MS)
      expect(await within(log).findByText(/Preparei a tabela/)).toBeInTheDocument()
    })

    it('stops polling the answer on a 4xx', async () => {
      const http = mockAgent({
        'GET /api/v1/agent/sessions/:id/messages/:mid': () => problem('not_found', 404),
      })
      renderApp('/agente')
      await ask('Liste os prazos da ata e do kickoff numa tabela.')
      await screen.findByRole('log', { name: 'Conversa' })
      for (let i = 0; i < 4; i++) await advance(AGENT_POLL_MS)
      expect(http.requests('GET /api/v1/agent/sessions/:id/messages/:mid')).toHaveLength(1)
    })

    it('keeps polling a confirmed action through a 5xx and shows it finished', async () => {
      const proposed = fixtures.agentActionProposed()
      const answer = { ...fixtures.agentMessageDone(), actions: [proposed] }
      const done = {
        ...proposed,
        status: 'done',
        counts: { done: 2, skipped: 0, failed: 0, pending: 0 },
        targets: proposed.targets.map((target) => ({ ...target, result: { status: 'done' } })),
      }
      let polls = 0
      const http = mockAgent({
        'GET /api/v1/agent/sessions/:id': () => ({ ...emptyDetail(), messages: [answer] }),
        'POST /api/v1/agent/actions/:id/confirm': () => ({ ...proposed, status: 'queued' }),
        'GET /api/v1/agent/actions/:id': () => (polls++ < 2 ? problem('internal_error', 502) : done),
      })
      renderApp(`/agente/${SESSION}`)
      const card = await screen.findByRole('region', { name: 'Ação proposta' })
      await userEvent.click(within(card).getByRole('button', { name: 'Confirmar' }))
      await advance(AGENT_POLL_MS)
      // The polls failed so far: the card still reads as running, with no error alert.
      expect(http.requests('GET /api/v1/agent/actions/:id').length).toBeGreaterThanOrEqual(1)
      expect(await within(card).findByText('Executando a ação')).toBeInTheDocument()
      expect(within(card).queryByRole('alert')).not.toBeInTheDocument()
      for (let i = 0; i < 3; i++) await advance(AGENT_POLL_MS)
      expect(await within(card).findByText(/Concluída · 2 feita\(s\)/)).toBeInTheDocument()
    })

    it('stops polling a confirmed action on a 4xx', async () => {
      const proposed = fixtures.agentActionProposed()
      const answer = { ...fixtures.agentMessageDone(), actions: [proposed] }
      const http = mockAgent({
        'GET /api/v1/agent/sessions/:id': () => ({ ...emptyDetail(), messages: [answer] }),
        'POST /api/v1/agent/actions/:id/confirm': () => ({ ...proposed, status: 'queued' }),
        'GET /api/v1/agent/actions/:id': () => problem('not_found', 404),
      })
      renderApp(`/agente/${SESSION}`)
      const card = await screen.findByRole('region', { name: 'Ação proposta' })
      await userEvent.click(within(card).getByRole('button', { name: 'Confirmar' }))
      for (let i = 0; i < 4; i++) await advance(AGENT_POLL_MS)
      expect(http.requests('GET /api/v1/agent/actions/:id')).toHaveLength(1)
    })
  })
})
