// What the previous account's late answers do to the next one (#725), with the real query client, the real client and
// the real sign-out path: no write and no 401 of a session that ended reaches the cache or the guard of the next one.
import { QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { StaleSessionError } from '../api/client'
import { errorMessage } from '../api/problem'
import { i18n } from '../i18n'
import { FIELDS_KEY, useFields, useSetAutoFill } from '../features/organize/queries'
import { fieldsKey, recordingKey } from '../features/transcript/queries'
import { fixtures } from '../test/fixtures'
import { empty, problem } from '../test/http'
import { preloadRoute, renderApp } from '../test/render'
import { mockTranscriptApi, RECORDING_ID as RECORDING } from '../test/transcriptApi'
import { enterAccount } from './accountScope'
import { createQueryClient } from './queryClient'
import { ME_KEY } from './session'

beforeAll(() => preloadRoute('/gravacoes/x', '/entrar'))

afterEach(() => {
  vi.unstubAllGlobals()
  window.sessionStorage.clear()
})

const LATE_TITLE = 'Título tardio da conta A'
const other = { ...fixtures.me(), user: { ...fixtures.me().user, id: 'outra-conta', name: 'Beatriz Souza' } }

function gate() {
  let open!: () => void
  const opened = new Promise<void>((resolve) => (open = resolve))
  return { opened, open }
}

const flush = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 20))
  })

/** The recording page of account A with a collections save and a field save in flight, held until `release`. */
async function pageWithSavesInFlight(extra: Parameters<typeof mockTranscriptApi>[0] = {}) {
  const user = userEvent.setup()
  const held = gate()
  const lateFields = fixtures.recordingFieldValues()
  lateFields.items = lateFields.items.map((item) =>
    item.field.builtin === 'title' ? { ...item, value: LATE_TITLE } : item,
  )
  const http = mockTranscriptApi({
    'PATCH /api/v1/recordings/:id': async () => {
      await held.opened
      return { ...fixtures.recordingTranscribed(), title: LATE_TITLE }
    },
    'PUT /api/v1/recordings/:id/fields/:field': async () => {
      await held.opened
      return lateFields
    },
    ...extra,
  })
  const view = renderApp(`/gravacoes/${RECORDING}`)
  const section = await screen.findByRole('region', { name: 'Campos' })
  const tags = await within(section).findByRole('group', { name: 'Tags' })
  await user.click(within(tags).getByRole('button', { name: 'Editar Tags' }))
  await user.click(within(tags).getByRole('button', { name: 'Salvar' }))
  await user.click(within(within(section).getByRole('group', { name: 'Coleções' })).getByRole('button', { name: 'Editar Coleções' }))
  await user.click(within(within(section).getByRole('group', { name: 'Coleções' })).getByRole('button', { name: 'Salvar' }))
  await vi.waitFor(() => {
    expect(http.requests('PATCH /api/v1/recordings/:id')).toHaveLength(1)
    expect(http.requests('PUT /api/v1/recordings/:id/fields/:field')).toHaveLength(1)
  })
  return { ...view, user, http, release: held.open }
}

const lateWritesLanded = (client: ReturnType<typeof renderApp>['client']) =>
  JSON.stringify(client.getQueryData(recordingKey(RECORDING)) ?? null).includes(LATE_TITLE) ||
  JSON.stringify(client.getQueryData(fieldsKey(RECORDING)) ?? null).includes(LATE_TITLE)

describe('the answer of a write that outlives its session', () => {
  it('account B signing in at the same URL: account A\'s late saves write nothing', async () => {
    const { client, release } = await pageWithSavesInFlight()
    await act(async () => {
      client.setQueryData(ME_KEY, other)
      enterAccount(client, other.user.id, ME_KEY)
    })
    release()
    await flush()
    expect(lateWritesLanded(client)).toBe(false)
    expect(screen.queryByText(LATE_TITLE)).not.toBeInTheDocument()
  })

  it('a session that expired: the late saves of the dead session write nothing', async () => {
    const { client, release, http } = await pageWithSavesInFlight()
    http.fetch.mockClear()
    // A 401 on any read ends the session and clears the cache.
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => problem('unauthorized', 401)),
    )
    await act(async () => {
      await client.refetchQueries({ queryKey: recordingKey(RECORDING), exact: true })
    })
    await screen.findByLabelText('E-mail')
    release()
    await flush()
    expect(lateWritesLanded(client)).toBe(false)
  })

  it('signing out: the late saves write nothing', async () => {
    const { client, release, user } = await pageWithSavesInFlight({ 'POST /api/v1/auth/logout': () => empty(204) })
    await user.click(screen.getByRole('button', { name: 'Sair' }))
    await screen.findByLabelText('E-mail')
    release()
    await flush()
    expect(lateWritesLanded(client)).toBe(false)
  })
})

describe('a late 401 of the previous account', () => {
  it('does not send the next account to the login form', async () => {
    const held = gate()
    const http = mockTranscriptApi({
      'PATCH /api/v1/recordings/:id': async () => {
        await held.opened
        return problem('unauthorized', 401)
      },
    })
    const user = userEvent.setup()
    const { client } = renderApp(`/gravacoes/${RECORDING}`)
    const section = await screen.findByRole('region', { name: 'Campos' })
    const collections = await within(section).findByRole('group', { name: 'Coleções' })
    await user.click(within(collections).getByRole('button', { name: 'Editar Coleções' }))
    await user.click(within(collections).getByRole('button', { name: 'Salvar' }))
    await vi.waitFor(() => expect(http.requests('PATCH /api/v1/recordings/:id')).toHaveLength(1))
    await act(async () => {
      client.setQueryData(ME_KEY, other)
      enterAccount(client, other.user.id, ME_KEY)
    })
    held.open()
    await flush()
    expect(client.getQueryData(ME_KEY)).toEqual(other)
    expect(screen.queryByLabelText('E-mail')).not.toBeInTheDocument()
  })

  it('a late read of the session of A never replaces B\'s', async () => {
    let phase: 'a' | 'b' = 'a'
    let hold = false
    const held = gate()
    const http = mockTranscriptApi({
      'GET /api/v1/me': async () => {
        if (phase === 'a' && hold) {
          await held.opened
          return fixtures.me()
        }
        return phase === 'a' ? fixtures.me() : other
      },
    })
    const { client } = renderApp(`/gravacoes/${RECORDING}`)
    await screen.findByRole('region', { name: 'Campos' })
    hold = true
    const before = http.requests('GET /api/v1/me').length
    const reading = client.refetchQueries({ queryKey: ME_KEY, exact: true })
    await vi.waitFor(() => expect(http.requests('GET /api/v1/me')).toHaveLength(before + 1))
    await act(async () => {
      client.setQueryData(ME_KEY, other)
      enterAccount(client, other.user.id, ME_KEY)
    })
    phase = 'b'
    held.open()
    await act(async () => {
      await reading
    })
    await flush()
    expect(client.getQueryData(ME_KEY)).toEqual(other)
  })
})

describe('what the previous account\'s late answer does besides onSuccess', () => {
  it('a refused optimistic toggle of A never writes A\'s previous list into B\'s fields', async () => {
    const held = gate()
    const listA = fixtures.fieldPage()
    const listB = { ...listA, items: listA.items.slice(0, 1) }
    mockTranscriptApi({
      'PATCH /api/v1/fields/:id': async () => {
        await held.opened
        return fixtures.fieldPage().items[0]
      },
    })
    const client = createQueryClient({ retry: false })
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    )
    const { result } = renderHook(
      () => {
        useFields()
        return useSetAutoFill()
      },
      { wrapper },
    )
    await vi.waitFor(() => expect(client.getQueryData(FIELDS_KEY)).toEqual(listA))
    await act(async () => {
      result.current.mutate({ id: listA.items[0].id, autoFill: !listA.items[0].auto_fill })
    })
    await vi.waitFor(() =>
      expect(client.getQueryData<typeof listA>(FIELDS_KEY)?.items[0].auto_fill).toBe(!listA.items[0].auto_fill),
    )
    window.sessionStorage.setItem('eclume-conta', 'conta-a')
    await act(async () => {
      enterAccount(client, 'conta-b', ME_KEY)
      client.setQueryData(FIELDS_KEY, listB)
    })
    held.open()
    await flush()
    await vi.waitFor(() => expect(result.current.isError || result.current.isSuccess).toBe(true))
    expect(client.getQueryData(FIELDS_KEY)).toEqual(listB)
  })

  it('a connection that drops after A\'s session ended does not write A\'s previous list into B\'s fields either', async () => {
    const held = gate()
    const listA = fixtures.fieldPage()
    const listB = { ...listA, items: listA.items.slice(0, 1) }
    mockTranscriptApi({
      'PATCH /api/v1/fields/:id': async () => {
        await held.opened
        throw new TypeError('Failed to fetch')
      },
    })
    const client = createQueryClient({ retry: false })
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    )
    const { result } = renderHook(
      () => {
        useFields()
        return useSetAutoFill()
      },
      { wrapper },
    )
    await vi.waitFor(() => expect(client.getQueryData(FIELDS_KEY)).toEqual(listA))
    await act(async () => {
      result.current.mutate({ id: listA.items[0].id, autoFill: !listA.items[0].auto_fill })
    })
    await vi.waitFor(() =>
      expect(client.getQueryData<typeof listA>(FIELDS_KEY)?.items[0].auto_fill).toBe(!listA.items[0].auto_fill),
    )
    window.sessionStorage.setItem('eclume-conta', 'conta-a')
    await act(async () => {
      enterAccount(client, 'conta-b', ME_KEY)
      client.setQueryData(FIELDS_KEY, listB)
    })
    held.open()
    await flush()
    await vi.waitFor(() => expect(result.current.isError || result.current.isSuccess).toBe(true))
    expect(client.getQueryData(FIELDS_KEY)).toEqual(listB)
  })

  it('shows the person no English message for a refused stale answer', () => {
    expect(errorMessage(new StaleSessionError())).toBe(i18n.t('errors:generic'))
  })

  it('every callback that writes to the cache on an error or on settling either checks the session or is guarded by an API error code', () => {
    const sources = import.meta.glob('../**/*.{ts,tsx}', { query: '?raw', import: 'default', eager: true }) as Record<string, string>
    const writing = Object.entries(sources).filter(
      ([path, text]) =>
        !/\.test\.|\/test\//.test(path) &&
        !path.includes('/features/admin/') &&
        /\bon(Error|Settled|Mutate)\b/.test(text) &&
        /setQueryData|invalidateQueries|removeQueries/.test(text),
    )
    // AccountPage and AwaitingSpeakers use `onSettled` only to close a dialog. chat.ts and segmentSplit.ts write only for a specific ApiError code (`chat_busy`, `transcript_changed`), which a stale answer never is.
    expect(writing.map(([path]) => path).sort()).toEqual([
      '../features/account/AccountPage.tsx',
      '../features/organize/queries.ts',
      '../features/transcript/AwaitingSpeakers.tsx',
      '../features/transcript/chat.ts',
      '../features/transcript/segmentSplit.ts',
    ])
    expect(sources['../features/organize/queries.ts']).toContain('currentAccountEpoch')
  })
})

describe('every mutation goes through the guarded client', () => {
  const sources = import.meta.glob('../**/*.{ts,tsx}', { query: '?raw', import: 'default', eager: true }) as Record<
    string,
    string
  >
  const code = Object.entries(sources).filter(([path]) => !/\.test\.|\/test\//.test(path))

  it('every file with a user mutation reaches the API through `api`, and nothing else calls fetch for a user mutation', () => {
    const mutating = code.filter(([path, text]) => text.includes('useMutation(') && !path.includes('/features/admin/'))
    expect(mutating.length).toBeGreaterThan(30)
    for (const [path, text] of mutating) expect(text, path).toMatch(/import\s*\{[^}]*\bapi\b[^}]*\}\s*from\s*["'](?:\.\.\/)+api\/client["']/)
    const direct = code.filter(([, text]) => /(?<![.\w])fetch\(|XMLHttpRequest/.test(text)).map(([path]) => path)
    // The presigned part upload (`multipart.ts`) and the static installers manifest (`installers.ts`): neither writes a user's data to the cache.
    expect(direct.sort()).toEqual(['../features/desktop/installers.ts', '../upload/multipart.ts'])
  })
})
