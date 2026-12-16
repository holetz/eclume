// A save or a delete of recording A that is still in flight when the person leaves A (#746), on the recording page. The
// page on show when the request ends decides: a delete that ends away from A does not pull the person off the page
// they are on, and a save of A that fails away from its form says so. Through the real page, route and query client;
// the second recording is in the cache, so going straight to it keeps the page mounted.
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { clearLateNotices } from '../../app/lateNotice'
import { fixtures } from '../../test/fixtures'
import { empty, problem } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'
import { mockTranscriptApi, openTranscript, RECORDING_ID as FIRST } from '../../test/transcriptApi'
import { fieldsKey, markersKey, recordingKey, summaryKey, transcriptKey } from './queries'

beforeAll(() => preloadRoute('/gravacoes/x', '/tags', '/'))

afterEach(() => {
  vi.unstubAllGlobals()
  clearLateNotices()
})

const SECOND = '01928f3a-1c00-7a00-8001-000000000402'

/** The same content under other ids, as the second recording has; the segment ids stay (`seg-0002` is per transcript). */
const asSecond = <T,>(value: T): T =>
  JSON.parse(JSON.stringify(value).replaceAll('01928f3a-1c00-7a00-8000-', '01928f3a-1c00-7a00-8001-'))

/** A request that answers when the test says so. */
function gate() {
  let open!: () => void
  const opened = new Promise<void>((resolve) => (open = resolve))
  return { opened, open }
}

async function twoRecordings(extra: Parameters<typeof mockTranscriptApi>[0]) {
  const second = asSecond({ ...fixtures.recordingTranscribed(), title: 'Reunião B' })
  second.id = SECOND
  const http = mockTranscriptApi({
    'GET /api/v1/tags': () => fixtures.tagList(),
    'GET /api/v1/recordings': () => fixtures.recordingPage(),
    'GET /api/v1/me/tag-assignment': () => ({ auto_fill: false, instructions: '', mode: 'fixed', new_limit: 0, catalog_count: 0, catalog_limit: 100 }),
    ...extra,
  })
  const view = renderApp(`/gravacoes/${FIRST}`)
  view.client.setQueryData(recordingKey(SECOND), second)
  view.client.setQueryData(fieldsKey(SECOND), fixtures.recordingFieldValues())
  view.client.setQueryData(summaryKey(SECOND), asSecond(fixtures.summaryState()))
  view.client.setQueryData(markersKey(SECOND), asSecond(fixtures.markerPage()))
  view.client.setQueryData(transcriptKey(second.transcript_id!), asSecond(fixtures.transcript()))
  return { ...view, http }
}

type View = Awaited<ReturnType<typeof twoRecordings>>

const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 50)))

/** Leaves for the path; the leave warning, when the page asks it, is answered with Descartar. */
async function leaveTo(router: View['router'], path: string) {
  await act(async () => {
    void router.navigate(path)
    await new Promise((resolve) => setTimeout(resolve, 50))
  })
  const dialog = screen.queryByRole('dialog')
  if (dialog) {
    await userEvent.click(within(dialog).getByRole('button', { name: 'Descartar' }))
    await settle()
  }
}

async function confirmDelete(http: View['http']) {
  await userEvent.click(await screen.findByRole('button', { name: 'Excluir' }))
  const dialog = screen.getByRole('dialog', { name: 'Excluir a gravação?' })
  await userEvent.click(within(dialog).getByRole('button', { name: 'Excluir' }))
  await waitFor(() => expect(http.requests('DELETE /api/v1/recordings/:id')).toHaveLength(1))
}

const deleteAfter = (release: ReturnType<typeof gate>) => ({
  'DELETE /api/v1/recordings/:id': async () => {
    await release.opened
    return empty()
  },
})

describe('a delete of recording A that ends after the person left A', () => {
  it('does not navigate when the person is on B', async () => {
    const release = gate()
    const { router, http } = await twoRecordings(deleteAfter(release))
    await confirmDelete(http)
    await leaveTo(router, `/gravacoes/${SECOND}`)
    await screen.findByRole('heading', { level: 1, name: 'Reunião B' })
    release.open()
    await settle()
    expect(router.state.location.pathname).toBe(`/gravacoes/${SECOND}`)
    expect(screen.getByRole('heading', { level: 1, name: 'Reunião B' })).toBeInTheDocument()
  })

  it('still goes back with the notice when it ends on A\'s own page', async () => {
    const release = gate()
    const { router, http } = await twoRecordings(deleteAfter(release))
    await confirmDelete(http)
    release.open()
    await waitFor(() => expect(router.state.location.pathname).toBe('/'))
    expect(await screen.findByText('Gravação excluída.')).toBeInTheDocument()
  })

  it('still goes back when the person left A and came back to it before the end', async () => {
    const release = gate()
    const { router, http } = await twoRecordings(deleteAfter(release))
    await confirmDelete(http)
    await leaveTo(router, `/gravacoes/${SECOND}`)
    await screen.findByRole('heading', { level: 1, name: 'Reunião B' })
    await leaveTo(router, `/gravacoes/${FIRST}`)
    await screen.findByRole('heading', { level: 1, name: 'Alinhamento do programa de lideranças' })
    release.open()
    await waitFor(() => expect(router.state.location.pathname).toBe('/'))
  })

  it('does not navigate when the person left the area entirely', async () => {
    const release = gate()
    const { router, http } = await twoRecordings(deleteAfter(release))
    await confirmDelete(http)
    await leaveTo(router, '/tags')
    release.open()
    await settle()
    expect(router.state.location.pathname).toBe('/tags')
  })
})

describe('a save of recording A that fails after the person left A', () => {
  const failing = (route: string, release: ReturnType<typeof gate>) => ({
    [route]: async () => {
      await release.opened
      return problem('internal_error', 500)
    },
  })

  it('the summary: says A was not saved, and leaves B alone', async () => {
    const release = gate()
    const user = userEvent.setup()
    const { router, http } = await twoRecordings(failing('PUT /api/v1/recordings/:id/summary', release))
    const section = await screen.findByRole('region', { name: 'Resumo' })
    await user.click(await within(section).findByRole('button', { name: 'Editar' }))
    const editor = within(screen.getByRole('region', { name: 'Editando o resumo' }))
    await user.type(editor.getByRole('textbox', { name: 'Resumo em Markdown' }), 'ALTERADO')
    await user.click(editor.getByRole('button', { name: 'Salvar' }))
    await waitFor(() => expect(http.requests('PUT /api/v1/recordings/:id/summary')).toHaveLength(1))
    await leaveTo(router, `/gravacoes/${SECOND}`)
    await screen.findByRole('heading', { level: 1, name: 'Reunião B' })
    release.open()
    const notice = await screen.findByRole('alert')
    expect(notice).toHaveTextContent('Alinhamento do programa de lideranças')
    expect(notice).toHaveTextContent('não foram salvas')
  })

  it('a field: says A was not saved', async () => {
    const release = gate()
    const user = userEvent.setup()
    const { router, http } = await twoRecordings(failing('PUT /api/v1/recordings/:id/fields/:field', release))
    const section = await screen.findByRole('region', { name: 'Campos' })
    await user.click(within(await within(section).findByRole('group', { name: 'Título' })).getByRole('button', { name: 'Editar Título' }))
    await user.type(within(section).getByRole('textbox', { name: 'Título' }), 'ALTERADO')
    await user.click(within(section).getByRole('button', { name: 'Salvar' }))
    await waitFor(() => expect(http.requests('PUT /api/v1/recordings/:id/fields/:field')).toHaveLength(1))
    await leaveTo(router, `/gravacoes/${SECOND}`)
    await screen.findByRole('heading', { level: 1, name: 'Reunião B' })
    release.open()
    const notice = await screen.findByRole('alert')
    expect(notice).toHaveTextContent('Alinhamento do programa de lideranças')
    expect(notice).toHaveTextContent('não foram salvas')
  })

  it('a segment correction: says A was not saved', async () => {
    const release = gate()
    const user = userEvent.setup()
    const { router, http } = await twoRecordings(failing('PATCH /api/v1/transcripts/:id/segments/:segment', release))
    await openTranscript()
    const list = await screen.findByRole('list', { name: 'Falas' })
    await user.click(within(list).getByRole('button', { name: 'Corrigir a fala de Locutor 2 em 00:00:12' }))
    await user.type(within(list).getByRole('textbox'), 'ALTERADO')
    await user.click(within(list).getByRole('button', { name: 'Salvar' }))
    await waitFor(() => expect(http.requests('PATCH /api/v1/transcripts/:id/segments/:segment')).toHaveLength(1))
    await leaveTo(router, `/gravacoes/${SECOND}`)
    await screen.findByRole('heading', { level: 1, name: 'Reunião B' })
    release.open()
    const notice = await screen.findByRole('alert')
    expect(notice).toHaveTextContent('Alinhamento do programa de lideranças')
    expect(notice).toHaveTextContent('não foram salvas')
  })
})
