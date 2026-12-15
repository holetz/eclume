import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { CSRF_HEADER } from '../../api/client'
import { fixtures } from '../../test/fixtures'
import { problem } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'
import { mockTranscriptApi, openSpeakers, openTranscript, RECORDING_ID } from '../../test/transcriptApi'

beforeAll(() => preloadRoute('/gravacoes/x'))

afterEach(() => {
  vi.unstubAllGlobals()
  document.cookie = 'eclume_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/'
})

async function openPage() {
  renderApp(`/gravacoes/${RECORDING_ID}`)
  await openTranscript()
  return openSpeakers()
}

describe('transcript editing', () => {
  it('renames a speaker and updates their segments', async () => {
    document.cookie = 'eclume_csrf=abc; path=/'
    const http = mockTranscriptApi({
      'PATCH /api/v1/transcripts/:id/speakers/:speaker': async (request) => {
        const body = (await request.json()) as { label: string }
        return { ...fixtures.transcript().speakers[2], label: body.label }
      },
    })
    const panel = await openPage()
    await userEvent.click(within(panel).getByRole('button', { name: 'Renomear Locutor 3' }))
    const input = within(panel).getByLabelText('Novo nome de Locutor 3')
    await userEvent.clear(input)
    await userEvent.type(input, 'Joana Prado{Enter}')

    expect(await within(panel).findByText('Joana Prado')).toBeInTheDocument()
    const segmentList = screen.getByRole('list', { name: 'Falas' })
    expect(within(segmentList).getAllByText('Joana Prado')).toHaveLength(3)
    const request = http.requests('PATCH /api/v1/transcripts/:id/speakers/:speaker')[0]
    expect(new URL(request.url).pathname).toMatch(/\/speakers\/S3$/)
    expect(request.headers.get(CSRF_HEADER)).toBe('abc')
  })

  it('shows the error of a refused rename', async () => {
    mockTranscriptApi({
      'PATCH /api/v1/transcripts/:id/speakers/:speaker': () => problem('forbidden', 403),
    })
    const panel = await openPage()
    await userEvent.click(within(panel).getByRole('button', { name: 'Renomear Locutor 2' }))
    await userEvent.click(within(panel).getByRole('button', { name: 'Salvar' }))
    expect(await within(panel).findByRole('alert')).toHaveTextContent(/permissão/)
  })

  it('merges speakers and then shows the returned transcript', async () => {
    const merged = fixtures.transcript()
    merged.speakers = merged.speakers.filter((s) => s.id !== 'S3')
    merged.segments = merged.segments.map((s) => (s.speaker_id === 'S3' ? { ...s, speaker_id: 'S2' } : s))
    const http = mockTranscriptApi({
      'POST /api/v1/transcripts/:id/speakers/merge': () => merged,
    })
    const panel = await openPage()
    await userEvent.click(within(panel).getByRole('button', { name: 'Mesclar locutores' }))
    await userEvent.selectOptions(within(panel).getByLabelText('Manter o locutor'), 'S2')
    const mergeButton = within(panel).getByRole('button', { name: 'Mesclar' })
    expect(mergeButton).toBeDisabled()
    await userEvent.click(within(panel).getByRole('checkbox', { name: 'Locutor 3' }))
    await userEvent.click(mergeButton)

    expect(await within(panel).findByText('Locutor 3 mesclado em Locutor 2.')).toBeInTheDocument()
    expect(within(panel).queryByRole('button', { name: 'Renomear Locutor 3' })).not.toBeInTheDocument()
    const body = await http.requests('POST /api/v1/transcripts/:id/speakers/merge')[0].json()
    expect(body).toEqual({ source_speaker_ids: ['S3'], target_speaker_id: 'S2' })
  })

  it('corrects the text of a segment', async () => {
    const http = mockTranscriptApi({
      'PATCH /api/v1/transcripts/:id/segments/:segment': async (request) => {
        const body = (await request.json()) as { text: string }
        return { ...fixtures.transcript().segments[1], text: body.text }
      },
    })
    await openPage()
    const segmentList = screen.getByRole('list', { name: 'Falas' })
    await userEvent.click(within(segmentList).getByRole('button', { name: 'Corrigir a fala de Locutor 2 em 00:00:12' }))
    const field = within(segmentList).getByLabelText('Texto da fala de Locutor 2 em 00:00:12')
    await userEvent.clear(field)
    await userEvent.type(field, 'Texto corrigido.{Control>}{Enter}{/Control}')

    expect(await within(segmentList).findByText('Texto corrigido.')).toBeInTheDocument()
    expect(within(segmentList).queryByRole('textbox')).not.toBeInTheDocument()
    const request = http.requests('PATCH /api/v1/transcripts/:id/segments/:segment')[0]
    expect(new URL(request.url).pathname).toMatch(/\/segments\/seg-0002$/)
    expect(await request.json()).toEqual({ text: 'Texto corrigido.' })
  })

  it('Esc cancels the correction without calling the API', async () => {
    const http = mockTranscriptApi()
    await openPage()
    const segmentList = screen.getByRole('list', { name: 'Falas' })
    await userEvent.click(within(segmentList).getByRole('button', { name: 'Corrigir a fala de Locutor 2 em 00:00:12' }))
    await userEvent.type(within(segmentList).getByRole('textbox'), ' extra{Escape}')
    expect(within(segmentList).queryByRole('textbox')).not.toBeInTheDocument()
    expect(http.calls.some((r) => r.method === 'PATCH')).toBe(false)
  })

  describe('an unsaved correction', () => {
    const FIX_SECOND = 'Corrigir a fala de Locutor 2 em 00:00:12'

    async function typeCorrection() {
      mockTranscriptApi()
      await openPage()
      const segmentList = screen.getByRole('list', { name: 'Falas' })
      await userEvent.click(within(segmentList).getByRole('button', { name: FIX_SECOND }))
      const field = within(segmentList).getByRole('textbox')
      await userEvent.type(field, ' extra')
      return { segmentList, field }
    }

    it('asks before another segment is opened, and keeps the text on continuing', async () => {
      const { segmentList, field } = await typeCorrection()
      await userEvent.click(within(segmentList).getAllByRole('button', { name: /^Corrigir a fala de/ })[0])
      const dialog = await screen.findByRole('dialog', { name: 'Descartar a correção?' })
      await userEvent.click(within(dialog).getByRole('button', { name: 'Cancelar' }))
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      expect(within(segmentList).getAllByRole('textbox')).toHaveLength(1)
      expect((field as HTMLTextAreaElement).value).toContain(' extra')
    })

    it('opens the other segment once the discard is confirmed', async () => {
      const { segmentList } = await typeCorrection()
      await userEvent.click(within(segmentList).getAllByRole('button', { name: /^Corrigir a fala de/ })[0])
      const dialog = await screen.findByRole('dialog', { name: 'Descartar a correção?' })
      await userEvent.click(within(dialog).getByRole('button', { name: 'Descartar' }))
      expect(within(segmentList).getAllByRole('textbox')).toHaveLength(1)
      expect((within(segmentList).getByRole('textbox') as HTMLTextAreaElement).value).not.toContain(' extra')
    })

    it('asks before the transcript is collapsed', async () => {
      const { segmentList, field } = await typeCorrection()
      const summary = screen.getByText(
        (_, element) => element?.tagName === 'SUMMARY' && Boolean(element.textContent?.startsWith('Transcrição')),
      )
      await userEvent.click(summary)
      const dialog = await screen.findByRole('dialog', { name: 'Descartar a correção?' })
      await userEvent.click(within(dialog).getByRole('button', { name: 'Cancelar' }))
      expect(segmentList).toBeInTheDocument()
      expect((field as HTMLTextAreaElement).value).toContain(' extra')
    })

    it('asks before leaving the recording', async () => {
      const { segmentList } = await typeCorrection()
      const nav = screen.getByRole('navigation', { name: 'Principal' })
      await userEvent.click(within(nav).getByRole('link', { name: 'Biblioteca' }))
      const dialog = await screen.findByRole('dialog', { name: 'Descartar a correção?' })
      await userEvent.click(within(dialog).getByRole('button', { name: 'Continuar editando' }))
      expect((within(segmentList).getByRole('textbox') as HTMLTextAreaElement).value).toContain(' extra')
    })

    it('never asks when the text is unchanged', async () => {
      mockTranscriptApi()
      await openPage()
      const segmentList = screen.getByRole('list', { name: 'Falas' })
      await userEvent.click(within(segmentList).getByRole('button', { name: FIX_SECOND }))
      await userEvent.click(within(segmentList).getAllByRole('button', { name: /^Corrigir a fala de/ })[0])
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      const summary = screen.getByText(
        (_, element) => element?.tagName === 'SUMMARY' && Boolean(element.textContent?.startsWith('Transcrição')),
      )
      await userEvent.click(summary)
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      expect(screen.queryByRole('list', { name: 'Falas' })).not.toBeInTheDocument()
    })
  })

  it('splits a segment at a word, with a speaker per part', async () => {
    const before = fixtures.transcript()
    const words = before.segments[1].words ?? []
    const first = {
      ...before.segments[1],
      words: undefined,
      text: words
        .slice(0, 10)
        .map((w) => w.text)
        .join(' '),
    }
    const second = {
      ...first,
      id: 'seg-0002-2',
      speaker_id: 'S3',
      start_ms: words[10].start_ms ?? 0,
      text: 'Segunda parte devolvida.',
    }
    const after = {
      ...before,
      revision: before.revision + 1,
      segments: [before.segments[0], first, second, ...before.segments.slice(2)],
    }
    const http = mockTranscriptApi({ 'POST /api/v1/transcripts/:id/segments/:segment/split': () => after })
    await openPage()
    const segmentList = screen.getByRole('list', { name: 'Falas' })
    await userEvent.click(within(segmentList).getByRole('button', { name: 'Dividir a fala de Locutor 2 em 00:00:12' }))
    const form = await within(segmentList).findByRole('form', { name: 'Dividir a fala de Locutor 2 em 00:00:12' })
    const apply = within(form).getByRole('button', { name: 'Dividir' })
    expect(apply).toBeDisabled()
    await userEvent.click(
      within(form).getByRole('button', { name: `Dividir antes da palavra 11, “${words[10].text}”` }),
    )
    const parts = within(within(form).getByRole('list', { name: 'As duas partes' })).getAllByRole('listitem')
    expect(parts[0]).toHaveTextContent(words[9].text)
    expect(parts[1]).toHaveTextContent(words[10].text)
    await userEvent.selectOptions(within(form).getByLabelText('Locutor da segunda parte'), 'S3')
    await userEvent.click(apply)

    expect(await within(segmentList).findByText('Segunda parte devolvida.')).toBeInTheDocument()
    expect(within(segmentList).queryByRole('form')).not.toBeInTheDocument()
    const request = http.requests('POST /api/v1/transcripts/:id/segments/:segment/split')[0]
    expect(new URL(request.url).pathname).toMatch(/\/segments\/seg-0002\/split$/)
    expect(await request.json()).toEqual({
      base_revision: before.revision,
      at_word: 10,
      first_speaker_id: 'S2',
      second_speaker_id: 'S3',
    })
    const wordsRead = http.requests('GET /api/v1/transcripts/:id').some((r) => r.url.includes('include=words'))
    expect(wordsRead).toBe(true)
  })

  it('explains that a segment without words cannot be split', async () => {
    const transcript = fixtures.transcript()
    mockTranscriptApi()
    await openPage()
    const segmentList = screen.getByRole('list', { name: 'Falas' })
    const name = `Dividir a fala de ${transcript.speakers[0].label} em 00:00:24`
    await userEvent.click(within(segmentList).getByRole('button', { name }))
    const form = await within(segmentList).findByRole('form', { name })
    expect(await within(form).findByText(/antes de corrigir o texto/)).toBeInTheDocument()
    expect(within(form).queryByRole('button', { name: 'Dividir' })).not.toBeInTheDocument()
  })

  it('shows the 409 message when the transcript changed meanwhile', async () => {
    const words = fixtures.transcript().segments[1].words ?? []
    mockTranscriptApi({
      'POST /api/v1/transcripts/:id/segments/:segment/split': () => problem('transcript_changed', 409),
    })
    await openPage()
    const segmentList = screen.getByRole('list', { name: 'Falas' })
    await userEvent.click(within(segmentList).getByRole('button', { name: 'Dividir a fala de Locutor 2 em 00:00:12' }))
    const form = await within(segmentList).findByRole('form', { name: 'Dividir a fala de Locutor 2 em 00:00:12' })
    await userEvent.click(within(form).getByRole('button', { name: `Dividir antes da palavra 4, “${words[3].text}”` }))
    await userEvent.click(within(form).getByRole('button', { name: 'Dividir' }))
    expect(await within(form).findByRole('alert')).toHaveTextContent('A transcrição mudou nesse meio-tempo')
  })
})
