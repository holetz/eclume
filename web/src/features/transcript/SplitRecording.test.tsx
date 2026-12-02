import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { fixtures } from '../../test/fixtures'
import { problem } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'
import { mockTranscriptApi, RECORDING_ID as RECORDING } from '../../test/transcriptApi'

beforeAll(() => preloadRoute('/gravacoes/x'))

afterEach(() => vi.unstubAllGlobals())

const FIRST_PART = '01928f3a-1c00-7a00-8000-000000000a02'

async function openSplit() {
  const user = userEvent.setup()
  await user.click(await screen.findByRole('button', { name: 'Dividir…' }))
  return { user, dialog: await screen.findByRole('dialog', { name: 'Dividir esta gravação?' }) }
}

describe('split a recording', () => {
  it('cuts at a marker, shows both durations and opens the first new recording when done', async () => {
    const http = mockTranscriptApi({
      'POST /api/v1/recordings/:id/split': () => fixtures.recordingSplitQueued(),
      'GET /api/v1/recording-splits/:id': () => fixtures.recordingSplitDone(),
    })
    renderApp(`/gravacoes/${RECORDING}`)
    const { user, dialog } = await openSplit()
    const point = within(dialog).getByLabelText('Cortar em')
    // The current position (0 s) is too short: the first marker comes chosen.
    expect(point).toHaveValue('42000')
    expect(within(dialog).getByText('Parte 1: 00:00:42 · Parte 2: 00:02:04')).toBeInTheDocument()
    await user.selectOptions(point, '131500')
    expect(within(dialog).getByText('Parte 1: 00:02:11 · Parte 2: 00:00:34')).toBeInTheDocument()

    await user.click(within(dialog).getByRole('button', { name: 'Dividir' }))
    await waitFor(() =>
      expect(http.requests('GET /api/v1/recordings/:id').some((r) => r.url.endsWith(FIRST_PART))).toBe(true),
    )
    expect(await http.requests('POST /api/v1/recordings/:id/split')[0].json()).toEqual({
      at_ms: 131_500,
      discard_after: false,
    })
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  it('refuses a point with less than 30 s on a side and can discard the part after the cut', async () => {
    const http = mockTranscriptApi({
      'POST /api/v1/recordings/:id/split': () => fixtures.recordingSplitQueued(),
      'GET /api/v1/recording-splits/:id': () => fixtures.recordingSplitQueued(),
    })
    renderApp(`/gravacoes/${RECORDING}`)
    const { user, dialog } = await openSplit()
    await user.selectOptions(within(dialog).getByLabelText('Cortar em'), '0')
    expect(within(dialog).getByRole('alert')).toHaveTextContent('Cada parte precisa de pelo menos 30 segundos.')
    expect(within(dialog).getByRole('button', { name: 'Dividir' })).toBeDisabled()

    await user.selectOptions(within(dialog).getByLabelText('Cortar em'), '42000')
    await user.click(within(dialog).getByRole('checkbox', { name: 'Descartar a parte depois do corte' }))
    expect(within(dialog).getByText('Fica: 00:00:42 · Descartado: 00:02:04')).toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: 'Manter a parte 1' }))
    expect(await within(dialog).findByText('Dividindo o áudio…')).toBeInTheDocument()
    expect(await http.requests('POST /api/v1/recordings/:id/split')[0].json()).toEqual({
      at_ms: 42_000,
      discard_after: true,
    })
  })

  it('says why the split failed and keeps the recording', async () => {
    mockTranscriptApi({
      'POST /api/v1/recordings/:id/split': () => fixtures.recordingSplitQueued(),
      'GET /api/v1/recording-splits/:id': () => ({
        ...fixtures.recordingSplitQueued(),
        state: 'failed',
        error: { code: 'audio_cut_failed', message: 'ffmpeg failed' },
      }),
    })
    renderApp(`/gravacoes/${RECORDING}`)
    const { user, dialog } = await openSplit()
    await user.click(within(dialog).getByRole('button', { name: 'Dividir' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(
      'A divisão falhou e a gravação ficou como estava. Não foi possível cortar o áudio.',
    )
  })

  it('puts a busy recording into words', async () => {
    mockTranscriptApi({
      'POST /api/v1/recordings/:id/split': () => problem('recording_busy', 409),
    })
    renderApp(`/gravacoes/${RECORDING}`)
    const { user, dialog } = await openSplit()
    await user.click(within(dialog).getByRole('button', { name: 'Dividir' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('A gravação está sendo transcrita.')
  })

  it('is not offered while the recording is being transcribed', async () => {
    mockTranscriptApi({ 'GET /api/v1/recordings/:id': () => fixtures.recordingQueued() })
    renderApp(`/gravacoes/${RECORDING}`)
    await screen.findByRole('heading', { level: 1 })
    expect(screen.queryByRole('button', { name: 'Dividir…' })).not.toBeInTheDocument()
  })
})
