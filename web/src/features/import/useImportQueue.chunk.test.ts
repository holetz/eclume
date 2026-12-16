// A chunk that fails to load (old tab after a deploy, network drop) must not blank the screen, reload the page
// under the person or lose the files already in the queue: the conversion and upload code load on demand.
// The app's own `watchChunkReload` is installed, as in `main.tsx`: Vite fires `vite:preloadError` before the
// failed `import()` rejects, and that listener reloads the page.
import { QueryClientProvider } from '@tanstack/react-query'
import { act, render, renderHook, waitFor } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as chunkReload from '../../app/chunkReload'
import { createQueryClient } from '../../app/queryClient'

const MODIFIED = new Date('2026-09-23T16:00:00Z')
const CHUNK_ERROR = 'Failed to fetch dynamically imported module: /assets/media-convert-old.js'

let client = createQueryClient({ retry: false })
function wrapper({ children }: { children: ReactNode }) {
  return createElement(QueryClientProvider, { client }, children)
}

const convertAudio = vi.fn()
const runUpload = vi.fn()
let stopWatching = () => {}
/** The `vite:preloadError` events the failed chunks fired, as the listener left them. */
let preloadErrors: Event[] = []
let gate: Promise<void> | null = null

/** Registers the two on-demand modules: either failing like a missing chunk or working (after `gate`, if any). */
function serve(online: boolean) {
  vi.resetModules()
  // One instance of the reload module, the one the listener belongs to: a reset registry must not split its state.
  vi.doMock('../../app/chunkReload', () => chunkReload)
  vi.doMock('../../lib/media-convert', async () => {
    if (gate) await gate
    if (!online) fail()
    return {
      convertAudio,
      probeMedia: vi.fn().mockResolvedValue(null),
      readRecordedAt: vi.fn().mockResolvedValue({ at: MODIFIED, source: 'metadata', precision: 'minute', detail: 'x' }),
      OUTPUT_FORMAT: { extension: '.ogg', mimeType: 'audio/ogg' },
    }
  })
  vi.doMock('../../upload/multipart', async () => {
    if (gate) await gate
    if (!online) fail()
    return { runUpload, cancelUpload: vi.fn().mockResolvedValue(undefined) }
  })
}

function fail(): never {
  const event = new Event('vite:preloadError', { cancelable: true })
  preloadErrors.push(event)
  window.dispatchEvent(event)
  throw new Error(CHUNK_ERROR)
}

/** The page was not reloaded for it: the listener neither stamped the reload window nor took the error. */
function notReloaded() {
  expect(preloadErrors.length).toBeGreaterThan(0)
  expect(preloadErrors.every((event) => !event.defaultPrevented)).toBe(true)
  expect(window.sessionStorage.getItem('eclume-recarga-chunk')).toBeNull()
}

async function mountQueue() {
  const { useImportQueue } = await import('./useImportQueue')
  return renderHook(() => useImportQueue(), { wrapper })
}

beforeEach(() => {
  client = createQueryClient({ retry: false })
  preloadErrors = []
  gate = null
  window.sessionStorage.clear()
  stopWatching = chunkReload.watchChunkReload()
  convertAudio.mockResolvedValue({ blob: new Blob(['x']), sha256: 'sha', durationSec: 60, engine: 'webcodecs' })
  runUpload.mockResolvedValue({ recordingId: 'rec-1', deduplicated: false })
})

afterEach(() => {
  stopWatching()
  window.sessionStorage.clear()
  vi.doUnmock('../../lib/media-convert')
  vi.doUnmock('../../upload/multipart')
  vi.doUnmock('../../app/chunkReload')
  vi.clearAllMocks()
})

const file = () => new File(['a'], 'kickoff.m4a', { lastModified: MODIFIED.getTime() })

describe('import queue with a chunk that does not load', () => {
  it('keeps the added file, ready with the modification date, and does not reload the page', async () => {
    serve(false)
    const { result } = await mountQueue()
    act(() => result.current.add([file()]))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('ready'))
    expect(result.current.items[0].date.source).toBe('file_date')
    expect(result.current.items).toHaveLength(1)
    notReloaded()
  })

  it('turns a send into a retryable error without a reload or dropping the file', async () => {
    serve(false)
    const { result } = await mountQueue()
    act(() => result.current.add([file()]))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('ready'))
    preloadErrors = []

    act(() => result.current.send())
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('error'))
    expect(result.current.items[0].file.name).toBe('kickoff.m4a')
    expect(result.current.sending).toBe(false)
    expect(runUpload).not.toHaveBeenCalled()
    notReloaded()

    // A browser that does not cache the failed fetch loads it on the next try. (The module registry is reset here
    // to stand for that; where the failure is cached, the next test applies.)
    serve(true)
    act(() => result.current.retry(result.current.items[0].id))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('done'))
    expect(runUpload).toHaveBeenCalledTimes(1)
  })

  it('does not reload for the idle warm-up that fails, and leaves the queue as it was', async () => {
    serve(false)
    const { result } = await mountQueue()
    act(() => result.current.add([file()]))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('ready'))
    preloadErrors = []
    const { preloadImportEngines } = await import('./useImportQueue')

    preloadImportEngines()
    await waitFor(() => expect(preloadErrors.length).toBeGreaterThan(0))
    await act(async () => {})
    notReloaded()
    expect(result.current.items).toHaveLength(1)
  })

  it('where the failure stays cached, asks before a reload while files are queued, and never drops them itself', async () => {
    serve(false)
    const { ImportProvider } = await import('./ImportProvider')
    const { useImportContext } = await import('./importContext')
    let queue!: ReturnType<typeof useImportContext>
    function Probe() {
      queue = useImportContext()
      return null
    }
    render(createElement(QueryClientProvider, { client }, createElement(ImportProvider, null, createElement(Probe))))
    act(() => queue.add([file()]))
    await waitFor(() => expect(queue.items[0].state.kind).toBe('ready'))
    act(() => queue.send())
    await waitFor(() => expect(queue.items[0].state.kind).toBe('error'))

    // Retrying fails again (the browser serves the cached failure): the file is still there, with its error.
    act(() => queue.retry(queue.items[0].id))
    await waitFor(() => expect(queue.items[0].state.kind).toBe('error'))
    expect(queue.items).toHaveLength(1)
    notReloaded()

    const leave = new Event('beforeunload', { cancelable: true })
    window.dispatchEvent(leave)
    expect(leave.defaultPrevented).toBe(true)
  })

  it('does not ask before leaving when nothing is queued', async () => {
    serve(false)
    const { ImportProvider } = await import('./ImportProvider')
    render(createElement(QueryClientProvider, { client }, createElement(ImportProvider, null)))
    const leave = new Event('beforeunload', { cancelable: true })
    window.dispatchEvent(leave)
    expect(leave.defaultPrevented).toBe(false)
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

describe('import queue while the engine loads', () => {
  async function sendWithSlowLoad() {
    serve(true)
    const { result } = await mountQueue()
    act(() => result.current.add([file()]))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('ready'))
    let open!: () => void
    gate = new Promise<void>((resolve) => (open = resolve))
    serve(true)
    act(() => result.current.send())
    // Busy right away: the item is not "ready" while the code loads.
    expect(result.current.items[0].state.kind).toBe('converting')
    return { result, open }
  }

  it('refuses Remove while the code loads, so the file cannot leave the list and still be sent', async () => {
    const { result, open } = await sendWithSlowLoad()
    act(() => result.current.remove(result.current.items[0].id))
    expect(result.current.items).toHaveLength(1)
    await act(async () => open())
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('done'))
  })

  it('Cancel during the load stops the send: nothing converts or uploads', async () => {
    const { result, open } = await sendWithSlowLoad()
    act(() => result.current.cancel(result.current.items[0].id))
    expect(result.current.items[0].state.kind).toBe('canceled')
    await act(async () => open())
    await act(async () => {})
    expect(convertAudio).not.toHaveBeenCalled()
    expect(runUpload).not.toHaveBeenCalled()
    expect(result.current.items[0].state.kind).toBe('canceled')
  })
})
