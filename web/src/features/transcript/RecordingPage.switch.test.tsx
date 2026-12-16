// Going straight from one recording to another on the same route (a notification, a link) keeps the page mounted. What
// is open on the first recording (a field form, the summary editor, a segment correction) must not follow to the
// second, and Save must never write the first one's text onto it (#725). Through the real page, route and query client;
// the second recording is in the cache, as when it was opened before, so the page does not unmount in between.
import { act, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { fixtures } from '../../test/fixtures'
import { preloadRoute, renderApp } from '../../test/render'
import { mockTranscriptApi, openTranscript, RECORDING_ID as FIRST } from '../../test/transcriptApi'
import { fieldsKey, markersKey, recordingKey, summaryKey, transcriptKey } from './queries'

beforeAll(() => preloadRoute('/gravacoes/x'))

afterEach(() => vi.unstubAllGlobals())

const SECOND = '01928f3a-1c00-7a00-8001-000000000402'
const TYPED = 'TEXTO-DA-GRAVACAO-A'

/** The same content under other ids, as the second recording has; the segment ids stay (`seg-0002` is per transcript) and so do the user's own field ids. */
const asSecond = <T,>(value: T): T =>
  JSON.parse(JSON.stringify(value).replaceAll('01928f3a-1c00-7a00-8000-', '01928f3a-1c00-7a00-8001-'))

async function twoRecordings() {
  const second = asSecond({ ...fixtures.recordingTranscribed(), title: 'Reunião B' })
  second.id = SECOND
  const http = mockTranscriptApi({
    'PUT /api/v1/recordings/:id/summary': () => fixtures.summaryState().current,
    'PATCH /api/v1/transcripts/:id/segments/:segment': () => fixtures.transcript().segments[1],
    'PUT /api/v1/recordings/:id/fields/:field': () => fixtures.recordingFieldValues(),
  })
  const view = renderApp(`/gravacoes/${FIRST}`)
  view.client.setQueryData(recordingKey(SECOND), second)
  view.client.setQueryData(fieldsKey(SECOND), fixtures.recordingFieldValues())
  view.client.setQueryData(summaryKey(SECOND), asSecond(fixtures.summaryState()))
  view.client.setQueryData(markersKey(SECOND), asSecond(fixtures.markerPage()))
  view.client.setQueryData(transcriptKey(second.transcript_id!), asSecond(fixtures.transcript()))
  return { ...view, http }
}

/** Goes to the second recording; the leave warning, when the page asks it, is answered with Descartar. */
async function goToSecond(router: Awaited<ReturnType<typeof twoRecordings>>['router']) {
  await act(async () => {
    void router.navigate(`/gravacoes/${SECOND}`)
    await new Promise((resolve) => setTimeout(resolve, 50))
  })
  const dialog = screen.queryByRole('dialog')
  if (dialog) {
    await userEvent.click(within(dialog).getByRole('button', { name: 'Descartar' }))
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50))
    })
  }
  await screen.findByRole('heading', { level: 1, name: 'Reunião B' })
}

describe('from recording A straight to recording B', () => {
  it('an open field form does not follow: no form on B, and nothing of A\'s text is written onto B', async () => {
    const user = userEvent.setup()
    const { router, http } = await twoRecordings()
    const section = await screen.findByRole('region', { name: 'Campos' })
    for (const name of ['Tags', 'Título']) {
      await user.click(within(await within(section).findByRole('group', { name })).getByRole('button', { name: `Editar ${name}` }))
      await user.type(within(section).getByRole('textbox', { name }), TYPED)
    }
    await goToSecond(router)
    const fields = screen.getByRole('region', { name: 'Campos' })
    expect(within(fields).queryByRole('textbox')).not.toBeInTheDocument()
    expect(within(fields).queryByRole('button', { name: 'Salvar' })).not.toBeInTheDocument()
    expect(http.requests('PUT /api/v1/recordings/:id/fields/:field')).toHaveLength(0)
  })

  it('an open summary editor does not follow', async () => {
    const user = userEvent.setup()
    const { router, http } = await twoRecordings()
    const section = await screen.findByRole('region', { name: 'Resumo' })
    await user.click(await within(section).findByRole('button', { name: 'Editar' }))
    await user.type(
      within(screen.getByRole('region', { name: 'Editando o resumo' })).getByRole('textbox', { name: 'Resumo em Markdown' }),
      TYPED,
    )
    await goToSecond(router)
    expect(screen.queryByRole('region', { name: 'Editando o resumo' })).not.toBeInTheDocument()
    expect(screen.queryByDisplayValue(new RegExp(TYPED))).not.toBeInTheDocument()
    expect(http.requests('PUT /api/v1/recordings/:id/summary')).toHaveLength(0)
  })

  it('an open segment correction does not follow', async () => {
    const user = userEvent.setup()
    const { router, http } = await twoRecordings()
    await openTranscript()
    const list = await screen.findByRole('list', { name: 'Falas' })
    await user.click(within(list).getByRole('button', { name: 'Corrigir a fala de Locutor 2 em 00:00:12' }))
    await user.type(within(list).getByRole('textbox'), TYPED)
    await goToSecond(router)
    expect(screen.queryByDisplayValue(new RegExp(TYPED))).not.toBeInTheDocument()
    expect(http.requests('PATCH /api/v1/transcripts/:id/segments/:segment')).toHaveLength(0)
  })
})
