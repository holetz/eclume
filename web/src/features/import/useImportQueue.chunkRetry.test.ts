// Spec 732. After a chunk of the import fails: (1) the idle preload never reloads the page, shows nothing and does not
// run offline, and the real use asks for the chunk again; (2) with files queued, the item says to reload the page and
// add the files again (a browser may remember a failed `import()`, so retrying is not promised), while a real connection
// failure keeps its own message. The failed import is a stub: this proves what the app does, not what a browser remembers.
import { QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as chunkReload from '../../app/chunkReload'
import { createQueryClient } from '../../app/queryClient'
import enImport from '../../i18n/en/import'
import ptImport from '../../i18n/pt-BR/import'

const MODIFIED = new Date('2026-09-23T16:00:00Z')
const STAMP = 'eclume-recarga-chunk'
const BROWSER_WORDING = [
  'Failed to fetch dynamically imported module: /assets/ffmpeg-old.js',
  'error loading dynamically imported module: /assets/ffmpeg-old.js',
  'Importing a module script failed.',
]

let client = createQueryClient({ retry: false })
function wrapper({ children }: { children: ReactNode }) {
  return createElement(QueryClientProvider, { client }, children)
}

const uploadFile = vi.fn()
let stopWatching = () => {}
let preloadErrors: Event[] = []
let engineLoads = 0

function missingChunk(wording = BROWSER_WORDING[0]): never {
  const event = new Event('vite:preloadError', { cancelable: true })
  preloadErrors.push(event)
  window.dispatchEvent(event)
  throw new Error(wording)
}

const engine = () => ({
  convertAudio: vi.fn().mockResolvedValue({ blob: new Blob(['x']), sha256: 'sha', durationSec: 60, engine: 'ffmpeg' }),
  probeMedia: vi.fn().mockResolvedValue(null),
  readRecordedAt: vi.fn().mockResolvedValue({ at: MODIFIED, source: 'metadata', precision: 'minute', detail: 'x' }),
  OUTPUT_FORMAT: { extension: '.ogg', mimeType: 'audio/ogg' },
})

function serve(convert: () => object) {
  vi.resetModules()
  vi.doMock('../../app/chunkReload', () => chunkReload)
  vi.doMock('../../lib/media-convert', () => {
    engineLoads += 1
    return convert()
  })
  vi.doMock('../../upload/multipart', () => ({ runUpload: uploadFile, cancelUpload: vi.fn().mockResolvedValue(undefined) }))
}

/** The registry is reset by `serve`, so the queue and the catalogs it reads must come from the same fresh instance. */
async function mountQueue() {
  const { startI18n } = await import('../../i18n')
  await startI18n('en')
  const { useImportQueue } = await import('./useImportQueue')
  return renderHook(() => useImportQueue(), { wrapper })
}
const t = async (key: string) => ((await import('../../i18n')).i18n.t as (key: string) => string)(key)

const file = () => new File(['a'], 'kickoff.m4a', { lastModified: MODIFIED.getTime() })
const reloaded = () => preloadErrors.some((event) => event.defaultPrevented) || window.sessionStorage.getItem(STAMP) !== null

beforeEach(() => {
  client = createQueryClient({ retry: false })
  preloadErrors = []
  engineLoads = 0
  window.sessionStorage.clear()
  stopWatching = chunkReload.watchChunkReload()
  uploadFile.mockResolvedValue({ recordingId: 'rec-1', deduplicated: false })
})

afterEach(() => {
  stopWatching()
  window.sessionStorage.clear()
  vi.unstubAllGlobals()
  vi.doUnmock('../../lib/media-convert')
  vi.doUnmock('../../upload/multipart')
  vi.doUnmock('../../app/chunkReload')
  vi.clearAllMocks()
})

describe('the idle preload', () => {
  it('failing with an empty queue never reloads the page, and the chunk is requested again when needed', async () => {
    serve(() => missingChunk())
    const { preloadImportEngines } = await import('./useImportQueue')
    const { result } = await mountQueue()
    preloadImportEngines()
    await waitFor(() => expect(preloadErrors.length).toBeGreaterThan(0))
    await act(async () => {})
    expect(reloaded()).toBe(false)
    expect(result.current.items).toEqual([])

    // The module now loads: the real use imports again instead of reusing the failed preload.
    const before = engineLoads
    serve(engine)
    act(() => result.current.add([file()]))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('ready'))
    expect(engineLoads).toBeGreaterThan(0)
    expect(before).toBeGreaterThan(0)
    act(() => result.current.send())
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('done'))
  })

  it('does not run while the browser is offline', async () => {
    vi.stubGlobal('navigator', { ...navigator, onLine: false })
    serve(engine)
    const { preloadImportEngines } = await import('./useImportQueue')
    preloadImportEngines()
    await act(async () => {})
    expect(engineLoads).toBe(0)
  })

  it('a route chunk failing after the preload settled still reloads as before', async () => {
    serve(() => missingChunk())
    const { preloadImportEngines } = await import('./useImportQueue')
    preloadImportEngines()
    await waitFor(() => expect(preloadErrors.length).toBeGreaterThan(0))
    await act(async () => {})
    window.dispatchEvent(new Event('vite:preloadError', { cancelable: true }))
    expect(window.sessionStorage.getItem(STAMP)).not.toBeNull()
  })
})

describe('a failed chunk with files queued', () => {
  it.each(BROWSER_WORDING)('a nested chunk failing at conversion says to reload and add the files again (%s), and drops nothing', async (wording) => {
    serve(() => ({ ...engine(), convertAudio: vi.fn().mockRejectedValue(new Error(wording)) }))
    const { result } = await mountQueue()
    act(() => result.current.add([file()]))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('ready'))
    act(() => result.current.send())
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('error'))
    const state = result.current.items[0].state
    expect(state.kind === 'error' && state.message).toBe(await t('import:status.chunkFailed'))
    expect(state.kind === 'error' && state.message).toMatch(/reload the page and add the files again/i)
    expect(result.current.items).toHaveLength(1)
  })

  it('the engine module itself failing to load says it too, and keeps the file', async () => {
    serve(() => missingChunk())
    const { result } = await mountQueue()
    act(() => result.current.add([file()]))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('ready'))
    act(() => result.current.send())
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('error'))
    const state = result.current.items[0].state
    expect(state.kind === 'error' && state.message).toBe(await t('import:status.chunkFailed'))
    expect(result.current.items).toHaveLength(1)
    expect(reloaded()).toBe(false)
  })

  it('a chunk failure wrapped by the conversion (as `cause`) is the same message', async () => {
    serve(() => ({
      ...engine(),
      convertAudio: vi.fn().mockRejectedValue(
        Object.assign(new Error('Conversion failed.'), { name: 'MediaConvertError', code: 'failed', cause: new Error(BROWSER_WORDING[2]) }),
      ),
    }))
    const { result } = await mountQueue()
    act(() => result.current.add([file()]))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('ready'))
    act(() => result.current.send())
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('error'))
    const state = result.current.items[0].state
    expect(state.kind === 'error' && state.message).toBe(await t('import:status.chunkFailed'))
  })

  it('a real connection failure keeps the connection message', async () => {
    serve(engine)
    uploadFile.mockRejectedValue(new TypeError('Failed to fetch'))
    const { result } = await mountQueue()
    act(() => result.current.add([file()]))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('ready'))
    act(() => result.current.send())
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('error'))
    const state = result.current.items[0].state
    expect(state.kind === 'error' && state.message).toBe(await t('errors:network'))
  })
})

describe('the message in both languages', () => {
  it('tells to reload and add the files again', () => {
    expect(enImport.status.chunkFailed).toMatch(/reload the page and add the files again/i)
    expect(ptImport.status.chunkFailed).toMatch(/recarregue a página e adicione os arquivos de novo/i)
  })
})
