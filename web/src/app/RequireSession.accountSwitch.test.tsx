// The account of the tab changes while the shell is mounted (another tab signs in, then this tab's session is read
// again): nothing of the previous account stays on screen, in the cache or in the tab's drafts, and the new account's
// own content loads (#742). The same account renewing its session keeps the page, the typing and the import queue.
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { checkEnvironment, convertAudio, probeMedia, readRecordedAt } from '../lib/media-convert'
import { fixtures } from '../test/fixtures'
import { mockFetch, problem } from '../test/http'
import { preloadRoute, renderApp } from '../test/render'
import { mockTranscriptApi, RECORDING_ID as RECORDING } from '../test/transcriptApi'
import { enterAccount } from './accountScope'
import { ME_KEY } from './session'

beforeAll(() => preloadRoute('/gravacoes/x'))

vi.mock('../lib/media-convert', async (original) => ({
  ...(await original<typeof import('../lib/media-convert')>()),
  checkEnvironment: vi.fn(),
  convertAudio: vi.fn(),
  probeMedia: vi.fn(),
  readRecordedAt: vi.fn(),
}))

beforeEach(() => {
  vi.mocked(checkEnvironment).mockReturnValue({ secureContext: true, webCodecs: true, subtleCrypto: true })
  vi.mocked(probeMedia).mockResolvedValue({ durationSec: 60, hasAudio: true, estimatedBytes: 1, engine: 'webcodecs' })
  vi.mocked(readRecordedAt).mockResolvedValue({
    at: new Date('2026-09-19T14:02:00Z'),
    source: 'metadata',
    precision: 'minute',
    detail: 'mvhd',
  })
  vi.mocked(convertAudio).mockResolvedValue({ blob: new Blob(['x']), sha256: 'abc', durationSec: 60, engine: 'webcodecs' })
})

afterEach(() => {
  vi.clearAllMocks()
  vi.unstubAllGlobals()
  window.sessionStorage.clear()
})

const other = { ...fixtures.me(), user: { ...fixtures.me().user, id: 'outra-conta', name: 'Beatriz Souza' } }
const A_TITLE = 'Planejamento semanal'
const B_TITLE = 'Reunião da conta B'
const LIBRARY = '/?visao=semana&data=2026-09-21'

/** The library of account A, with a file waiting in the import dialog; `account` is switched by the test. */
async function libraryWithQueue() {
  const user = userEvent.setup()
  const state = { account: 'a' as 'a' | 'b', hold: null as Promise<void> | null }
  mockFetch({
    'GET /api/v1/me': () => (state.account === 'a' ? fixtures.me() : other),
    'GET /api/v1/recordings': async () => {
      if (state.account === 'a') return fixtures.recordingWeekPage()
      await state.hold
      const page = fixtures.recordingWeekPage()
      return { ...page, items: [{ ...page.items[0]!, title: B_TITLE }] }
    },
    'GET /api/v1/tags': () => fixtures.tagList(),
    'GET /api/v1/collections': () => fixtures.collectionPage(),
    'GET /api/v1/fields': () => fixtures.fieldPage(),
    'GET /api/v1/people': () => fixtures.personPage(),
  })
  const view = renderApp(LIBRARY)
  expect(await screen.findAllByText(A_TITLE)).not.toHaveLength(0)
  await user.click(await screen.findByRole('button', { name: 'Importar arquivos' }))
  const dialog = await screen.findByRole('dialog', { name: 'Importar arquivos' })
  await user.upload(
    within(dialog).getByLabelText(/Solte áudio ou vídeo aqui/),
    new File(['a'], 'kickoff.m4a', { type: 'audio/mp4' }),
  )
  await within(dialog).findByText('Pronto para enviar')
  return { ...view, user, state }
}

describe('the account of the tab changes under a mounted shell', () => {
  it('the previous account\'s library, import queue and drafts leave; the new account loads its own, with a notice', async () => {
    const { client, state } = await libraryWithQueue()
    window.sessionStorage.setItem('eclume-resumo-rascunho:x', 'texto da conta A')

    state.account = 'b'
    await act(() => client.refetchQueries({ queryKey: ME_KEY }))

    expect(await screen.findAllByText(B_TITLE)).not.toHaveLength(0)
    expect(screen.queryByText(A_TITLE)).not.toBeInTheDocument()
    expect(screen.queryByText('kickoff.m4a')).not.toBeInTheDocument()
    expect(window.sessionStorage.getItem('eclume-resumo-rascunho:x')).toBeNull()
    expect(screen.getByRole('status', { name: /conta/i })).toHaveTextContent(/outra conta/i)
    expect(JSON.stringify(client.getQueryCache().getAll().map((query) => query.state.data))).not.toContain(A_TITLE)
  })

  it('the old account\'s library is not on screen while the new account\'s own is still loading', async () => {
    const { client, state } = await libraryWithQueue()
    let release!: () => void
    const held = new Promise<void>((resolve) => (release = resolve))
    state.hold = held
    state.account = 'b'
    await act(() => client.refetchQueries({ queryKey: ME_KEY }))
    await screen.findByRole('status', { name: /conta/i })
    expect(screen.queryByText(A_TITLE)).not.toBeInTheDocument()
    expect(client.getQueryData(['recordings', 'any'])).toBeUndefined()
    release()
    expect(await screen.findAllByText(B_TITLE)).not.toHaveLength(0)
  })

  it('a sign-in that marks the new account (enterAccount) while the shell is mounted does the same', async () => {
    const { client, state } = await libraryWithQueue()
    state.account = 'b'
    await act(async () => {
      client.setQueryData(ME_KEY, other)
      enterAccount(client, other.user.id, ME_KEY)
    })
    expect(await screen.findAllByText(B_TITLE)).not.toHaveLength(0)
    expect(screen.queryByText(A_TITLE)).not.toBeInTheDocument()
    expect(screen.queryByText('kickoff.m4a')).not.toBeInTheDocument()
  })

  it('the same account renewing its session keeps the page and the import queue, with no notice', async () => {
    const { client } = await libraryWithQueue()
    await act(() => client.refetchQueries({ queryKey: ME_KEY }))
    expect(screen.getAllByText(A_TITLE)).not.toHaveLength(0)
    expect(within(screen.getByRole('dialog', { name: 'Importar arquivos' })).getByText('Pronto para enviar')).toBeInTheDocument()
    expect(screen.queryByRole('status', { name: /conta/i })).not.toBeInTheDocument()
  })
})

describe('a write of the previous account that fails late', () => {
  it('its error is not shown to the new account', async () => {
    let fail!: () => void
    const held = new Promise<void>((resolve) => (fail = resolve))
    let account: 'a' | 'b' = 'a'
    mockTranscriptApi({
      'GET /api/v1/me': () => (account === 'a' ? fixtures.me() : other),
      'PATCH /api/v1/recordings/:id': async () => {
        await held
        return problem('unavailable', 503)
      },
    })
    const user = userEvent.setup()
    const { client } = renderApp(`/gravacoes/${RECORDING}`)
    const section = await screen.findByRole('region', { name: 'Campos' })
    const collections = await within(section).findByRole('group', { name: 'Coleções' })
    await user.click(within(collections).getByRole('button', { name: 'Editar Coleções' }))
    await user.click(within(collections).getByRole('button', { name: 'Salvar' }))

    account = 'b'
    await act(() => client.refetchQueries({ queryKey: ME_KEY }))
    await screen.findByRole('region', { name: 'Campos' })
    fail()
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 30))
    })
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
  })
})
