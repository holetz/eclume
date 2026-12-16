import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactNode } from 'react'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { fixtures } from '../../test/fixtures'
import { json } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'
import { mockTranscriptApi, openTranscript, RECORDING_ID as RECORDING } from '../../test/transcriptApi'

beforeAll(() => preloadRoute('/gravacoes/x'))

// Counts the renders of each segment row, without changing what they render.
const renders = vi.hoisted(() => ({ rows: 0 }))
vi.mock('./SegmentRow', async (original) => {
  const actual = await original<typeof import('./SegmentRow')>()
  const { memo } = await import('react')
  const Inner = (actual.SegmentRow as unknown as { type: (props: object) => ReactNode }).type
  const counted = (props: Parameters<typeof Inner>[0]) => {
    renders.rows += 1
    return Inner(props)
  }
  return { ...actual, SegmentRow: memo(counted) }
})

afterEach(() => {
  vi.unstubAllGlobals()
  window.sessionStorage.clear()
})

const FIX_SECOND = 'Corrigir a fala de Locutor 2 em 00:00:12'
const SEGMENT_DIALOG = 'Descartar a correção?'
const SUMMARY_DIALOG = 'Descartar a edição?'

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((done) => {
    resolve = done
  })
  return { promise, resolve }
}

async function openSegmentEditor() {
  await openTranscript()
  const list = await screen.findByRole('list', { name: 'Falas' })
  await userEvent.click(within(list).getByRole('button', { name: FIX_SECOND }))
  return { list, field: within(list).getByRole('textbox') as HTMLTextAreaElement }
}

async function openSummaryEditor() {
  const section = await screen.findByRole('region', { name: 'Resumo' })
  await userEvent.click(within(section).getByRole('button', { name: 'Editar' }))
  return screen.getByRole('region', { name: 'Editando o resumo' })
}

async function leave() {
  const nav = screen.getByRole('navigation', { name: 'Principal' })
  await userEvent.click(within(nav).getByRole('link', { name: 'Biblioteca' }))
}

describe('the leave guards of the recording page', () => {
  it('both editors open and only the segment changed: leaving asks', async () => {
    mockTranscriptApi()
    renderApp(`/gravacoes/${RECORDING}`)
    await openSummaryEditor()
    const { field } = await openSegmentEditor()
    await userEvent.type(field, ' extra')
    await leave()
    expect(await screen.findByRole('dialog', { name: SEGMENT_DIALOG })).toBeInTheDocument()
  })

  it('both editors open and only the summary changed: leaving asks', async () => {
    mockTranscriptApi()
    renderApp(`/gravacoes/${RECORDING}`)
    const editor = await openSummaryEditor()
    await openSegmentEditor()
    await userEvent.type(within(editor).getByRole('textbox'), ' mais')
    await leave()
    expect(await screen.findByRole('dialog', { name: SUMMARY_DIALOG })).toBeInTheDocument()
  })

  it('both changed: leaving asks, and keeping the edit keeps both texts', async () => {
    mockTranscriptApi()
    renderApp(`/gravacoes/${RECORDING}`)
    const editor = await openSummaryEditor()
    const { field } = await openSegmentEditor()
    await userEvent.type(field, ' extra')
    await userEvent.type(within(editor).getByRole('textbox'), ' mais')
    await leave()
    const dialog = await screen.findByRole('dialog')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Continuar editando' }))
    expect(field.value).toContain(' extra')
    expect(within(editor).getByRole('textbox')).toHaveValue(`${fixtures.summaryState().current!.content_md} mais`)
  })

  it('both changed: the dialog says both texts are lost; with one changed it keeps its own text', async () => {
    mockTranscriptApi()
    renderApp(`/gravacoes/${RECORDING}`)
    const editor = await openSummaryEditor()
    const { field } = await openSegmentEditor()
    await userEvent.type(field, ' extra')
    await userEvent.type(within(editor).getByRole('textbox'), ' mais')
    await leave()
    const dialog = await screen.findByRole('dialog', { name: 'Descartar todas as alterações?' })
    expect(within(dialog).getByText(/correção da fala e a edição do resumo/)).toBeInTheDocument()
    expect(screen.queryByRole('dialog', { name: SEGMENT_DIALOG })).not.toBeInTheDocument()
  })

  it('an unsaved summary asks even when the transcript loads after its editing started', async () => {
    const gate = deferred<void>()
    mockTranscriptApi({
      'GET /api/v1/transcripts/:id': async () => {
        await gate.promise
        return fixtures.transcript()
      },
    })
    renderApp(`/gravacoes/${RECORDING}`)
    const editor = await openSummaryEditor()
    await userEvent.type(within(editor).getByRole('textbox'), ' mais')
    await act(async () => {
      gate.resolve()
    })
    await screen.findByText(
      (_, element) => element?.tagName === 'SUMMARY' && Boolean(element.textContent?.startsWith('Transcrição')),
    )
    await leave()
    expect(await screen.findByRole('dialog', { name: SUMMARY_DIALOG })).toBeInTheDocument()
  })

  it('the dialog goes away when a save in flight lands, and the page is left', async () => {
    const save = deferred<void>()
    mockTranscriptApi({
      'PATCH /api/v1/transcripts/:id/segments/:segment': async () => {
        await save.promise
        return { ...fixtures.transcript().segments[1], text: 'texto novo' }
      },
    })
    renderApp(`/gravacoes/${RECORDING}`)
    const { field } = await openSegmentEditor()
    await userEvent.type(field, ' extra')
    await userEvent.click(screen.getByRole('button', { name: 'Salvar' }))
    await leave()
    expect(await screen.findByRole('dialog', { name: SEGMENT_DIALOG })).toBeInTheDocument()
    await act(async () => {
      save.resolve()
    })
    await waitFor(() => expect(screen.queryByRole('dialog', { name: SEGMENT_DIALOG })).not.toBeInTheDocument())
  })

  it('a save of one segment landing while another is edited keeps the other editor and its text', async () => {
    const save = deferred<void>()
    mockTranscriptApi({
      'PATCH /api/v1/transcripts/:id/segments/:segment': async () => {
        await save.promise
        return { ...fixtures.transcript().segments[1], text: 'texto novo' }
      },
    })
    renderApp(`/gravacoes/${RECORDING}`)
    const { list, field } = await openSegmentEditor()
    await userEvent.type(field, ' extra')
    await userEvent.click(screen.getByRole('button', { name: 'Salvar' }))
    await userEvent.click(within(list).getAllByRole('button', { name: /^Corrigir a fala de/ })[0])
    const dialog = await screen.findByRole('dialog', { name: SEGMENT_DIALOG })
    await userEvent.click(within(dialog).getByRole('button', { name: 'Descartar' }))
    const other = within(list).getByRole('textbox') as HTMLTextAreaElement
    await userEvent.type(other, ' segunda')
    await act(async () => {
      save.resolve()
    })
    expect(within(list).getByRole('textbox')).toBe(other)
    expect(other.value).toContain(' segunda')
  })
})

describe('rendering the segments while editing', () => {
  const COUNT = 300

  it('opening an editor, typing and Esc render only the segment being edited', async () => {
    const base = fixtures.transcript()
    mockTranscriptApi({
      'GET /api/v1/transcripts/:id': () => ({
        ...base,
        segments: Array.from({ length: COUNT }, (_, index) => ({
          ...base.segments[index % base.segments.length],
          id: `fala-${index}`,
          start_ms: index * 4000,
          end_ms: index * 4000 + 3999,
        })),
      }),
      'GET /api/v1/recordings/:id/markers': () => json(fixtures.markerPage()),
    })
    renderApp(`/gravacoes/${RECORDING}`)
    await openTranscript()
    const list = await screen.findByRole('list', { name: 'Falas' })
    const fix = within(list).getAllByRole('button', { name: /^Corrigir a fala de/ })[5]

    renders.rows = 0
    await userEvent.click(fix)
    expect(renders.rows).toBeLessThanOrEqual(1)

    renders.rows = 0
    await userEvent.type(within(list).getByRole('textbox'), 'x')
    expect(renders.rows).toBeLessThanOrEqual(1)

    renders.rows = 0
    await userEvent.type(within(list).getByRole('textbox'), '{Escape}')
    expect(renders.rows).toBeLessThanOrEqual(1)
  })
})
