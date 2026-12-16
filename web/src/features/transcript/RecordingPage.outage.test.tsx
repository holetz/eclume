// The recording page through an outage, with the real query client: what the page keeps, what it never brings back
// and how the first load of each read recovers. A fixed query state would have missed #713's defects.
import { act, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { fixtures } from '../../test/fixtures'
import { problem } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'
import { mockTranscriptApi, openTranscript, RECORDING_ID as RECORDING } from '../../test/transcriptApi'
import { recordingKey, summaryKey, transcriptKey } from './queries'

beforeAll(() => preloadRoute('/gravacoes/x', '/pessoas'))

afterEach(() => vi.unstubAllGlobals())

const TITLE = 'Alinhamento do programa de lideranças'
const FIX_SECOND = 'Corrigir a fala de Locutor 2 em 00:00:12'

/** The answers of one read, in order; the last one repeats. */
function sequence(...answers: Array<() => unknown>) {
  let reads = 0
  return () => answers[Math.min(reads++, answers.length - 1)]()
}

async function reread(client: ReturnType<typeof renderApp>['client'], queryKey: readonly unknown[]) {
  await act(async () => {
    await client.refetchQueries({ queryKey, exact: true })
    // React Query hands its notifications to the observers on a timer: let them reach the screen.
    await new Promise((resolve) => setTimeout(resolve, 0))
  })
}

// A 401 clears the user's cache and the session guard takes over (app/providers.tsx), so no old content is left to come back.
describe('a later 5xx never brings back what a 4xx took away', () => {
  it('the recording: after a 404, a 503 keeps the error and not the old content', async () => {
    mockTranscriptApi({
      'GET /api/v1/recordings/:id': sequence(
        () => fixtures.recordingTranscribed(),
        () => problem('not_found', 404),
        () => problem('unavailable', 503),
      ),
    })
    const { client } = renderApp(`/gravacoes/${RECORDING}`)
    expect(await screen.findByRole('heading', { level: 1, name: TITLE })).toBeInTheDocument()
    await reread(client, recordingKey(RECORDING))
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(screen.queryByRole('heading', { level: 1, name: TITLE })).not.toBeInTheDocument()
    await reread(client, recordingKey(RECORDING))
    expect(screen.getByRole('alert')).toBeInTheDocument()
    expect(screen.queryByRole('heading', { level: 1, name: TITLE })).not.toBeInTheDocument()
    expect(screen.queryByText(/Três turmas de 12 gestores cada/)).not.toBeInTheDocument()
  })

  it('the summary: after a 403, a 503 keeps the error and not the old summary', async () => {
    mockTranscriptApi({
      'GET /api/v1/recordings/:id/summary': sequence(
        () => fixtures.summaryState(),
        () => problem('forbidden', 403),
        () => problem('unavailable', 503),
      ),
    })
    const { client } = renderApp(`/gravacoes/${RECORDING}`)
    const section = await screen.findByRole('region', { name: 'Resumo' })
    expect(await within(section).findByText(/Três turmas de 12 gestores cada/)).toBeInTheDocument()
    await reread(client, summaryKey(RECORDING))
    expect(await screen.findByText('Você não tem permissão para esta ação.')).toBeInTheDocument()
    await reread(client, summaryKey(RECORDING))
    expect(screen.getByText('Você não tem permissão para esta ação.')).toBeInTheDocument()
    expect(screen.queryByText(/Três turmas de 12 gestores cada/)).not.toBeInTheDocument()
  })

  it('the transcript: after a 404, a 503 keeps the error and not the old transcript', async () => {
    mockTranscriptApi({
      'GET /api/v1/transcripts/:id': sequence(
        () => fixtures.transcript(),
        () => problem('not_found', 404),
        () => problem('unavailable', 503),
      ),
    })
    const { client } = renderApp(`/gravacoes/${RECORDING}`)
    await openTranscript()
    expect(await screen.findByRole('list', { name: 'Falas' })).toBeInTheDocument()
    await reread(client, transcriptKey(fixtures.recordingTranscribed().transcript_id!))
    expect(await screen.findByText('Não encontrado. Pode ter sido excluído.')).toBeInTheDocument()
    await reread(client, transcriptKey(fixtures.recordingTranscribed().transcript_id!))
    expect(screen.getByText('Não encontrado. Pode ter sido excluído.')).toBeInTheDocument()
    expect(screen.queryByRole('list', { name: 'Falas' })).not.toBeInTheDocument()
  })
})

describe('the transcript through an outage', () => {
  it('an unsaved segment correction survives a failed re-read and the recovery', async () => {
    const transcriptId = fixtures.recordingTranscribed().transcript_id!
    mockTranscriptApi({
      'GET /api/v1/transcripts/:id': sequence(
        () => fixtures.transcript(),
        () => problem('unavailable', 503),
        () => fixtures.transcript(),
      ),
    })
    const { client } = renderApp(`/gravacoes/${RECORDING}`)
    await openTranscript()
    const list = await screen.findByRole('list', { name: 'Falas' })
    await userEvent.click(within(list).getByRole('button', { name: FIX_SECOND }))
    await userEvent.type(within(list).getByRole('textbox'), ' extra')
    const draft = (within(list).getByRole('textbox') as HTMLTextAreaElement).value

    await reread(client, transcriptKey(transcriptId))
    expect(within(screen.getByRole('list', { name: 'Falas' })).getByRole('textbox')).toHaveValue(draft)
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    await reread(client, transcriptKey(transcriptId))
    expect(within(screen.getByRole('list', { name: 'Falas' })).getByRole('textbox')).toHaveValue(draft)
  })

  it('the first load that gets a 503 reads again by itself and shows the transcript', async () => {
    const http = mockTranscriptApi({
      'GET /api/v1/transcripts/:id': sequence(
        () => problem('unavailable', 503),
        () => fixtures.transcript(),
      ),
    })
    renderApp(`/gravacoes/${RECORDING}`)
    await vi.waitFor(() => expect(http.requests('GET /api/v1/transcripts/:id').length).toBeGreaterThanOrEqual(2), {
      timeout: 8000,
    })
    await openTranscript()
    expect(await screen.findByRole('list', { name: 'Falas' })).toBeInTheDocument()
  }, 20_000)
})

describe('a first load that keeps failing', () => {
  it('says so and offers the way back while it keeps reading', async () => {
    const http = mockTranscriptApi({
      'GET /api/v1/recordings/:id': () => problem('unavailable', 503),
    })
    renderApp(`/gravacoes/${RECORDING}`)
    const notice = await screen.findByText(/Não foi possível carregar a gravação/)
    expect(notice).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: '← Biblioteca' })).toHaveAttribute('href', '/')
    await vi.waitFor(() => expect(http.requests('GET /api/v1/recordings/:id').length).toBeGreaterThanOrEqual(2), {
      timeout: 8000,
    })
    // While it reads again, the notice does not flicker back to the plain loading status.
    expect(screen.getByText(/Não foi possível carregar a gravação/)).toBeInTheDocument()
  }, 20_000)
})

// The refusal belongs to the query, not to the page that was showing it (#720): it survives leaving and coming back,
// and a recording's 404 never shows on another.
describe('a refusal belongs to its recording', () => {
  const OTHER = '01928f3a-1c00-7a00-8000-000000000402'
  const SUMMARY_TEXT = /Três turmas de 12 gestores cada/

  it('reopening the page during an outage shows the refusal and nothing of the old content', async () => {
    const transcriptId = fixtures.recordingTranscribed().transcript_id!
    mockTranscriptApi({
      'GET /api/v1/recordings/:id': sequence(
        () => fixtures.recordingTranscribed(),
        () => problem('not_found', 404),
        () => problem('unavailable', 503),
      ),
    })
    const { client, router } = renderApp(`/gravacoes/${RECORDING}`)
    const section = await screen.findByRole('region', { name: 'Resumo' })
    expect(await within(section).findByText(SUMMARY_TEXT)).toBeInTheDocument()
    await screen.findByRole('heading', { level: 1, name: TITLE })
    await reread(client, recordingKey(RECORDING))
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    // The content of the recording, its summary and its transcript is gone from the cache, not only from the screen.
    expect(client.getQueryData(recordingKey(RECORDING))).toBeUndefined()
    expect(client.getQueryData(summaryKey(RECORDING))).toBeUndefined()
    expect(client.getQueryData(transcriptKey(transcriptId))).toBeUndefined()

    await act(async () => {
      await router.navigate('/pessoas')
    })
    await act(async () => {
      await router.navigate(`/gravacoes/${RECORDING}`)
    })
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(screen.queryByRole('heading', { level: 1, name: TITLE })).not.toBeInTheDocument()
    expect(screen.queryByText(SUMMARY_TEXT)).not.toBeInTheDocument()
    expect(client.getQueryData(summaryKey(RECORDING))).toBeUndefined()
  })

  it('the 404 of one recording never shows on another', async () => {
    const answers: Record<string, () => unknown> = {}
    const recordings = {
      [RECORDING]: sequence(
        () => ({ ...fixtures.recordingTranscribed(), title: 'Gravação B' }),
        () => problem('unavailable', 503),
      ),
      [OTHER]: sequence(
        () => ({ ...fixtures.recordingTranscribed(), id: OTHER, title: 'Gravação A' }),
        () => problem('not_found', 404),
      ),
    }
    mockTranscriptApi({
      'GET /api/v1/recordings/:id': (_request, params) => (answers[params.id] ??= recordings[params.id as keyof typeof recordings])(),
    })
    const { client, router } = renderApp(`/gravacoes/${RECORDING}`)
    expect(await screen.findByRole('heading', { level: 1, name: 'Gravação B' })).toBeInTheDocument()
    await reread(client, recordingKey(RECORDING))
    expect(screen.getByRole('heading', { level: 1, name: 'Gravação B' })).toBeInTheDocument()

    await act(async () => {
      await router.navigate(`/gravacoes/${OTHER}`)
    })
    expect(await screen.findByRole('heading', { level: 1, name: 'Gravação A' })).toBeInTheDocument()
    await reread(client, recordingKey(OTHER))
    expect(await screen.findByRole('alert')).toBeInTheDocument()

    await act(async () => {
      await router.navigate(`/gravacoes/${RECORDING}`)
    })
    expect(await screen.findByRole('heading', { level: 1, name: 'Gravação B' })).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('a recording restored later shows its new content', async () => {
    mockTranscriptApi({
      'GET /api/v1/recordings/:id': sequence(
        () => fixtures.recordingTranscribed(),
        () => problem('not_found', 404),
        () => problem('unavailable', 503),
        () => ({ ...fixtures.recordingTranscribed(), title: 'Gravação restaurada' }),
      ),
    })
    const { client } = renderApp(`/gravacoes/${RECORDING}`)
    await screen.findByRole('heading', { level: 1, name: TITLE })
    await reread(client, recordingKey(RECORDING))
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    await reread(client, recordingKey(RECORDING))
    expect(screen.getByRole('alert')).toBeInTheDocument()
    await reread(client, recordingKey(RECORDING))
    expect(await screen.findByRole('heading', { level: 1, name: 'Gravação restaurada' })).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })
})

// A 429 says nothing about the content being gone: what is loaded stays in the cache and on screen.
describe('a 429 keeps what is loaded', () => {
  it('the recording, its summary and its transcript stay on screen and in the cache', async () => {
    const transcriptId = fixtures.recordingTranscribed().transcript_id!
    mockTranscriptApi({
      'GET /api/v1/recordings/:id': sequence(() => fixtures.recordingTranscribed(), () => problem('rate_limited', 429)),
      'GET /api/v1/recordings/:id/summary': sequence(() => fixtures.summaryState(), () => problem('rate_limited', 429)),
      'GET /api/v1/transcripts/:id': sequence(() => fixtures.transcript(), () => problem('rate_limited', 429)),
    })
    const { client } = renderApp(`/gravacoes/${RECORDING}`)
    await openTranscript()
    const section = await screen.findByRole('region', { name: 'Resumo' })
    expect(await within(section).findByText(/Três turmas de 12 gestores cada/)).toBeInTheDocument()
    expect(await screen.findByRole('list', { name: 'Falas' })).toBeInTheDocument()
    await reread(client, recordingKey(RECORDING))
    await reread(client, summaryKey(RECORDING))
    await reread(client, transcriptKey(transcriptId))
    expect(client.getQueryData(recordingKey(RECORDING))).toBeDefined()
    expect(client.getQueryData(summaryKey(RECORDING))).toBeDefined()
    expect(client.getQueryData(transcriptKey(transcriptId))).toBeDefined()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.getByRole('heading', { level: 1, name: TITLE })).toBeInTheDocument()
    expect(within(screen.getByRole('region', { name: 'Resumo' })).getByText(/Três turmas de 12 gestores cada/)).toBeInTheDocument()
    expect(screen.getByRole('list', { name: 'Falas' })).toBeInTheDocument()
  })
})

