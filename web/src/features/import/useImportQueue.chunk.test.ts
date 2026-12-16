// A chunk that fails to load (old tab after a deploy, network drop) must not blank the screen or lose
// the files already in the queue: the conversion and upload code load on demand.
import { QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createQueryClient } from '../../app/queryClient'

const MODIFIED = new Date('2026-09-23T16:00:00Z')
const CHUNK_ERROR = 'Failed to fetch dynamically imported module: /assets/media-convert-old.js'

let client = createQueryClient({ retry: false })
function wrapper({ children }: { children: ReactNode }) {
  return createElement(QueryClientProvider, { client }, children)
}

const convertAudio = vi.fn()
const runUpload = vi.fn()

/** Registers the two on-demand modules: either failing like a missing chunk or working. */
function serve(online: boolean) {
  vi.resetModules()
  vi.doMock('../../lib/media-convert', () => {
    if (!online) throw new Error(CHUNK_ERROR)
    return {
      convertAudio,
      probeMedia: vi.fn().mockResolvedValue(null),
      readRecordedAt: vi.fn().mockResolvedValue({ at: MODIFIED, source: 'metadata', precision: 'minute', detail: 'x' }),
      OUTPUT_FORMAT: { extension: '.ogg', mimeType: 'audio/ogg' },
    }
  })
  vi.doMock('../../upload/multipart', () => {
    if (!online) throw new Error(CHUNK_ERROR)
    return { runUpload, cancelUpload: vi.fn().mockResolvedValue(undefined) }
  })
}

async function mountQueue() {
  const { useImportQueue } = await import('./useImportQueue')
  return renderHook(() => useImportQueue(), { wrapper })
}

beforeEach(() => {
  client = createQueryClient({ retry: false })
  convertAudio.mockResolvedValue({ blob: new Blob(['x']), sha256: 'sha', durationSec: 60, engine: 'webcodecs' })
  runUpload.mockResolvedValue({ recordingId: 'rec-1', deduplicated: false })
})

afterEach(() => {
  vi.doUnmock('../../lib/media-convert')
  vi.doUnmock('../../upload/multipart')
  vi.clearAllMocks()
})

const file = () => new File(['a'], 'kickoff.m4a', { lastModified: MODIFIED.getTime() })

describe('import queue with a chunk that does not load', () => {
  it('keeps the added file, ready with the modification date, when the reading code does not load', async () => {
    serve(false)
    const { result } = await mountQueue()
    act(() => result.current.add([file()]))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('ready'))
    expect(result.current.items[0].date.source).toBe('file_date')
    expect(result.current.items).toHaveLength(1)
  })

  it('turns a send into a retryable error without dropping the file, and the retry works once the chunk is back', async () => {
    serve(false)
    const { result } = await mountQueue()
    act(() => result.current.add([file()]))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('ready'))

    act(() => result.current.send())
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('error'))
    expect(result.current.items[0].file.name).toBe('kickoff.m4a')
    expect(result.current.sending).toBe(false)
    expect(runUpload).not.toHaveBeenCalled()

    // The connection is back (or the tab reloaded the chunk): the same item goes through.
    serve(true)
    act(() => result.current.retry(result.current.items[0].id))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('done'))
    expect(runUpload).toHaveBeenCalledTimes(1)
  })

  it('finishes an upload in progress when the connection drops after the code loaded', async () => {
    serve(true)
    const { result } = await mountQueue()
    act(() => result.current.add([file()]))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('ready'))
    let finish!: (value: { recordingId: string; deduplicated: boolean }) => void
    runUpload.mockImplementationOnce(() => new Promise((resolve) => (finish = resolve)))

    act(() => result.current.send())
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('uploading'))
    // From here the chunks are gone from the network; the run already holds them.
    serve(false)
    act(() => finish({ recordingId: 'rec-9', deduplicated: false }))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('done'))
  })
})
