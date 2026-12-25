import { act, configure, fireEvent, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { fixtures } from '../../test/fixtures'
import { preloadRoute, renderApp } from '../../test/render'
import { mockTranscriptApi, RECORDING_ID as RECORDING } from '../../test/transcriptApi'

beforeAll(() => preloadRoute('/gravacoes/x'))

// The 3,000 segments are CPU work: on two cores the first render takes 2.4 s, each role query over the list 0.3 s and the
// first test about 5 s; with four copies of this file on one core the tests take 21 s and 14 s, past the global limits (15 s a
// test, 5 s a `findBy`).
vi.setConfig({ testTimeout: 60_000 })
configure({ asyncUtilTimeout: 30_000 })

// Counts the renders of each segment and of the markers bar, without changing what they render.
const renders = vi.hoisted(() => ({ rows: 0, markerBar: 0 }))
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
vi.mock('./MarkerBar', async (original) => {
  const actual = await original<typeof import('./MarkerBar')>()
  return {
    ...actual,
    MarkerBar: (props: Parameters<typeof actual.MarkerBar>[0]) => {
      renders.markerBar += 1
      return actual.MarkerBar(props)
    },
  }
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

const COUNT = 3000
const STEP_MS = 4000

/** 3,000 segments from the fixture, with increasing ids and starts (4 s each). */
function longTranscript() {
  const base = fixtures.transcript()
  const segments = Array.from({ length: COUNT }, (_, index) => {
    const model = base.segments[index % base.segments.length]
    return { ...model, id: `fala-${index}`, start_ms: index * STEP_MS, end_ms: index * STEP_MS + STEP_MS - 1 }
  })
  return { ...base, segments }
}

function audio() {
  return screen.getByLabelText('Áudio da gravação') as HTMLAudioElement
}

function tick(ms: number) {
  act(() => {
    audio().currentTime = ms / 1000
    fireEvent.timeUpdate(audio())
  })
}

describe('long transcript', () => {
  it('a tick without a segment change renders no segment; the change renders two', async () => {
    mockTranscriptApi({ 'GET /api/v1/transcripts/:id': () => longTranscript() })
    renderApp(`/gravacoes/${RECORDING}?t=0`)
    const list = await screen.findByRole('list', { name: 'Falas' })
    expect(list.children).toHaveLength(COUNT)
    await screen.findByRole('group', { name: 'Marcadores' })

    tick(1000)
    renders.rows = 0
    renders.markerBar = 0
    tick(1500)
    tick(2000)
    expect(renders.rows).toBe(0)
    expect(renders.markerBar).toBe(0)

    tick(STEP_MS * 10 + 500)
    expect(renders.rows).toBe(2)
    expect(renders.markerBar).toBe(0)
    expect(list.children[10].querySelector('.segment')).toHaveAttribute('aria-current', 'true')
  })
})

describe('following the audio', () => {
  it('opens through ?t= centering the segment inside the list and follows the audio scrolling only the list, never the page', async () => {
    const intoView = vi.mocked(Element.prototype.scrollIntoView)
    const scrollTo = vi.mocked(Element.prototype.scrollTo)
    intoView.mockClear()
    scrollTo.mockClear()
    mockTranscriptApi({ 'GET /api/v1/transcripts/:id': () => longTranscript() })
    renderApp(`/gravacoes/${RECORDING}?t=${STEP_MS * 50 + 100}`)
    const list = await screen.findByRole('list', { name: 'Falas' })

    // The ?t= brings the list (not the segment) into the window, once, and centers the segment inside it.
    expect(intoView).toHaveBeenCalledTimes(1)
    expect(intoView.mock.contexts[0]).toBe(list)
    expect(scrollTo.mock.contexts).toContain(list)

    // The list is a 400 px container; the incoming segments sit below it.
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
      return (this === list ? { top: 0, height: 400 } : { top: 1000, height: 80 }) as DOMRect
    })
    intoView.mockClear()
    scrollTo.mockClear()
    tick(STEP_MS * 60 + 100)
    expect(scrollTo).toHaveBeenCalledTimes(1)
    expect(scrollTo.mock.contexts[0]).toBe(list)
    expect(scrollTo.mock.calls[0][0]).toMatchObject({ behavior: 'smooth' })
    expect(intoView).not.toHaveBeenCalled()

    // Without following, the segment change scrolls nothing.
    fireEvent.click(screen.getByRole('checkbox', { name: 'Acompanhar o áudio' }))
    scrollTo.mockClear()
    tick(STEP_MS * 61 + 100)
    expect(scrollTo).not.toHaveBeenCalled()
    expect(intoView).not.toHaveBeenCalled()
  })
})
