// A chunk that fails to load (old tab after a deploy, network drop) must not reload the page under files that are not
// sent yet, nor blank the screen or lose them. The app's own handler (`watchChunkReload`, as in `main.tsx`) is the
// real one here: Vite fires `vite:preloadError` before the failed `import()` rejects, and that listener reloads.
// The failing chunks are the ones the conversion loads by itself (Mediabunny, ffmpeg), not only the engine's own.
import { QueryClientProvider } from '@tanstack/react-query'
import { act, render, renderHook, waitFor } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as chunkReload from '../../app/chunkReload'
import { useBeforeUnloadWarning } from '../../app/leaveGuardContext'
import { createQueryClient } from '../../app/queryClient'

const MODIFIED = new Date('2026-09-23T16:00:00Z')
const CHUNK_ERROR = 'Failed to fetch dynamically imported module: /assets/ffmpeg-old.js'
const STAMP = 'eclume-recarga-chunk'

let client = createQueryClient({ retry: false })
function wrapper({ children }: { children: ReactNode }) {
  return createElement(QueryClientProvider, { client }, children)
}

const uploadFile = vi.fn()
let stopWatching = () => {}
/** The `vite:preloadError` events the failed chunks fired, as the listener left them. */
let preloadErrors: Event[] = []
let gate: Promise<void> | null = null

/** A chunk that does not load: Vite fires the event, then the `import()` rejects. */
function missingChunk(): never {
  const event = new Event('vite:preloadError', { cancelable: true })
  preloadErrors.push(event)
  window.dispatchEvent(event)
  throw new Error(CHUNK_ERROR)
}

/** The page was reloaded for it: the listener took the error and stamped the reload window. */
const reloaded = () => preloadErrors.length > 0 && preloadErrors.every((event) => event.defaultPrevented) && window.sessionStorage.getItem(STAMP) !== null
/** The page was not reloaded for any of them. */
function notReloaded() {
  expect(preloadErrors.length).toBeGreaterThan(0)
  expect(preloadErrors.every((event) => !event.defaultPrevented)).toBe(true)
  expect(window.sessionStorage.getItem(STAMP)).toBeNull()
}

/** The nested chunks: the real conversion library runs, and the chunks it loads inside fail (or do not). */
function serveNested(online: boolean) {
  vi.resetModules()
  // One instance of the reload module, the one the listener belongs to: a reset registry must not split its state.
  vi.doMock('../../app/chunkReload', () => chunkReload)
  vi.doMock('mediabunny', () => {
    if (!online) missingChunk()
    return {}
  })
  vi.doMock('../../lib/media-convert/ffmpeg', () => {
    if (!online) missingChunk()
    return { convertWithFfmpeg: vi.fn().mockResolvedValue(new Blob(['x'], { type: 'audio/ogg' })) }
  })
  vi.doMock('../../lib/media-convert/webcodecs', () => ({
    probeWithWebCodecs: vi.fn().mockResolvedValue({ hasAudio: true, durationSec: 60, decodable: false }),
    measureOutputDuration: vi.fn().mockResolvedValue(60),
  }))
  vi.doMock('../../upload/multipart', () => ({ runUpload: uploadFile, cancelUpload: vi.fn().mockResolvedValue(undefined) }))
}

/** The two on-demand modules themselves, working after `gate` (if any). */
function serveEngine() {
  vi.resetModules()
  vi.doMock('../../app/chunkReload', () => chunkReload)
  vi.doMock('../../lib/media-convert', async () => {
    if (gate) await gate
    return {
      convertAudio: vi.fn().mockResolvedValue({ blob: new Blob(['x']), sha256: 'sha', durationSec: 60, engine: 'ffmpeg' }),
      probeMedia: vi.fn().mockResolvedValue(null),
      readRecordedAt: vi.fn().mockResolvedValue({ at: MODIFIED, source: 'metadata', precision: 'minute', detail: 'x' }),
      OUTPUT_FORMAT: { extension: '.ogg', mimeType: 'audio/ogg' },
    }
  })
  vi.doMock('../../upload/multipart', () => ({ runUpload: uploadFile, cancelUpload: vi.fn().mockResolvedValue(undefined) }))
}

/** The engine modules themselves do not load. */
function serveEngineDown() {
  vi.resetModules()
  vi.doMock('../../app/chunkReload', () => chunkReload)
  vi.doMock('../../lib/media-convert', () => missingChunk())
  vi.doMock('../../upload/multipart', () => missingChunk())
}

async function mountQueue() {
  const { useImportQueue } = await import('./useImportQueue')
  return renderHook(() => useImportQueue(), { wrapper })
}

async function mountProvider() {
  const { ImportProvider } = await import('./ImportProvider')
  const { useImportContext } = await import('./importContext')
  const box: { queue?: ReturnType<typeof useImportContext> } = {}
  function Probe() {
    box.queue = useImportContext()
    return null
  }
  const view = render(createElement(QueryClientProvider, { client }, createElement(ImportProvider, null, createElement(Probe))))
  return { box, view }
}

const leaves = () => {
  const event = new Event('beforeunload', { cancelable: true })
  window.dispatchEvent(event)
  return event.defaultPrevented
}

/** What Vite does when a chunk of a route (or anything else) is missing, with no queue involved. */
function routeChunkFails() {
  try {
    missingChunk()
  } catch {
    // The rejection goes to the router's error element.
  }
}

beforeEach(() => {
  client = createQueryClient({ retry: false })
  preloadErrors = []
  gate = null
  window.sessionStorage.clear()
  stopWatching = chunkReload.watchChunkReload()
  vi.stubGlobal('isSecureContext', true)
  uploadFile.mockResolvedValue({ recordingId: 'rec-1', deduplicated: false })
})

afterEach(() => {
  stopWatching()
  window.sessionStorage.clear()
  vi.unstubAllGlobals()
  vi.doUnmock('mediabunny')
  vi.doUnmock('../../lib/media-convert')
  vi.doUnmock('../../lib/media-convert/ffmpeg')
  vi.doUnmock('../../lib/media-convert/webcodecs')
  vi.doUnmock('../../upload/multipart')
  vi.doUnmock('../../app/chunkReload')
  vi.clearAllMocks()
})

const file = () => new File(['a'], 'kickoff.m4a', { lastModified: MODIFIED.getTime() })

describe('a chunk the conversion loads fails while files are queued', () => {
  it('Mediabunny missing when a file is added: no reload, the file stays ready with the modification date', async () => {
    serveNested(false)
    const { result } = await mountQueue()
    act(() => result.current.add([file()]))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('ready'))
    expect(result.current.items[0].date.source).toBe('file_date')
    notReloaded()
  })

  it('ffmpeg missing on send: no reload, a retryable error, and the retry goes through once it loads', async () => {
    serveNested(false)
    const { result } = await mountQueue()
    act(() => result.current.add([file()]))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('ready'))
    preloadErrors = []

    act(() => result.current.send())
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('error'))
    expect(result.current.items[0].file.name).toBe('kickoff.m4a')
    expect(uploadFile).not.toHaveBeenCalled()
    notReloaded()

    // A browser that does not cache the failed fetch gets it on the next try (the registry reset stands for that).
    serveNested(true)
    act(() => result.current.retry(result.current.items[0].id))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('done'))
    expect(uploadFile).toHaveBeenCalledTimes(1)
  })

  it('the idle warm-up failing does not reload a page with a file queued', async () => {
    serveNested(true)
    const { result } = await mountQueue()
    act(() => result.current.add([file()]))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('ready'))
    serveEngineDown()
    const { preloadImportEngines } = await import('./useImportQueue')
    preloadImportEngines()
    await waitFor(() => expect(preloadErrors.length).toBeGreaterThan(0))
    await act(async () => {})
    notReloaded()
    expect(result.current.items).toHaveLength(1)
  })

  it('a route chunk failing meanwhile does not reload either', async () => {
    serveNested(true)
    const { result } = await mountQueue()
    act(() => result.current.add([file()]))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('ready'))
    routeChunkFails()
    notReloaded()
  })

  it('finishes an upload in progress when the connection drops after the code loaded', async () => {
    serveNested(true)
    const { result } = await mountQueue()
    act(() => result.current.add([file()]))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('ready'))
    let finish!: (value: { recordingId: string; deduplicated: boolean }) => void
    uploadFile.mockImplementationOnce(() => new Promise((resolve) => (finish = resolve)))
    act(() => result.current.send())
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('uploading'))
    serveNested(false)
    act(() => finish({ recordingId: 'rec-9', deduplicated: false }))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('done'))
  })
})

describe('the automatic reload with and without unsent files', () => {
  it('reloads for a failed chunk when the queue is empty', async () => {
    serveNested(true)
    await mountQueue()
    routeChunkFails()
    expect(reloaded()).toBe(true)
  })

  it('reloads when the queue holds only canceled and finished entries', async () => {
    serveNested(true)
    const { result } = await mountQueue()
    act(() => result.current.add([file(), file()]))
    await waitFor(() => expect(result.current.items.every((item) => item.state.kind === 'ready')).toBe(true))
    act(() => result.current.cancel(result.current.items[0].id))
    act(() => result.current.send())
    await waitFor(() => expect(result.current.items[1].state.kind).toBe('done'))
    expect(result.current.items.map((item) => item.state.kind)).toEqual(['canceled', 'done'])
    routeChunkFails()
    expect(reloaded()).toBe(true)
  })

  it('does not reload over unsaved text in a form', async () => {
    serveNested(true)
    const view = renderHook(() => useBeforeUnloadWarning(true))
    routeChunkFails()
    notReloaded()
    view.unmount()
    window.sessionStorage.clear()
    preloadErrors = []
    routeChunkFails()
    expect(reloaded()).toBe(true)
  })
})

describe('the warning on leaving the page', () => {
  it('asks while a file waits, fails or converts; stops asking once it is canceled or finished', async () => {
    serveNested(true)
    const { box } = await mountProvider()
    expect(leaves()).toBe(false)

    act(() => box.queue!.add([file()]))
    await waitFor(() => expect(box.queue!.items[0].state.kind).toBe('ready'))
    expect(leaves()).toBe(true)

    act(() => box.queue!.cancel(box.queue!.items[0].id))
    expect(leaves()).toBe(false)

    act(() => box.queue!.clearFinished())
    act(() => box.queue!.add([file()]))
    await waitFor(() => expect(box.queue!.items[0].state.kind).toBe('ready'))
    act(() => box.queue!.send())
    await waitFor(() => expect(box.queue!.items[0].state.kind).toBe('done'))
    expect(leaves()).toBe(false)
  })

  it('asks while a file sits in error after a failed chunk', async () => {
    serveNested(false)
    const { box } = await mountProvider()
    act(() => box.queue!.add([file()]))
    await waitFor(() => expect(box.queue!.items[0].state.kind).toBe('ready'))
    act(() => box.queue!.send())
    await waitFor(() => expect(box.queue!.items[0].state.kind).toBe('error'))
    expect(leaves()).toBe(true)
    notReloaded()
  })
})

describe('import queue while the engine loads', () => {
  async function sendWithSlowLoad() {
    serveEngine()
    const { result } = await mountQueue()
    act(() => result.current.add([file()]))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('ready'))
    let open!: () => void
    gate = new Promise<void>((resolve) => (open = resolve))
    serveEngine()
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

  it('Cancel during the load stops the send: nothing uploads', async () => {
    const { result, open } = await sendWithSlowLoad()
    act(() => result.current.cancel(result.current.items[0].id))
    expect(result.current.items[0].state.kind).toBe('canceled')
    await act(async () => open())
    await act(async () => {})
    expect(uploadFile).not.toHaveBeenCalled()
    expect(result.current.items[0].state.kind).toBe('canceled')
  })
})
