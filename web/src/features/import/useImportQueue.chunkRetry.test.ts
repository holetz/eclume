// Spec 732. After a chunk of the import fails: (1) nothing of the import is loaded at idle, so no idle failure can leave
// it unusable or reload an untouched page, and the first use requests the chunk; (2) with files queued, the item says to reload the page and
// add the files again (a browser may remember a failed `import()`, so retrying is not promised), while a real connection
// failure keeps its own message. The failed import is a stub: this proves what the app does, not what a browser remembers.
import { QueryClientProvider } from '@tanstack/react-query'
import { act, render, renderHook, waitFor } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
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
// The real conversion, imported once ahead: otherwise its first load counts in a `waitFor` of the test that runs it
// (the item stays 'converting'). Each test still evaluates its own instance, after `vi.resetModules`.
beforeAll(async () => {
  await import('../../lib/media-convert')
  await import('../../lib/media-convert/ffmpeg')
})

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
  vi.useRealTimers()
  stopWatching()
  window.sessionStorage.clear()
  vi.unstubAllGlobals()
  vi.doUnmock('../../lib/media-convert')
  vi.doUnmock('../../upload/multipart')
  vi.doUnmock('../../app/chunkReload')
  vi.clearAllMocks()
})

describe('nothing is loaded at idle', () => {
  async function mountProvider() {
    const { startI18n } = await import('../../i18n')
    await startI18n('en')
    const { ImportProvider } = await import('./ImportProvider')
    const { useImportContext } = await import('./importContext')
    const box: { queue?: ReturnType<typeof useImportContext> } = {}
    function Probe() {
      box.queue = useImportContext()
      return null
    }
    render(createElement(QueryClientProvider, { client }, createElement(ImportProvider, null, createElement(Probe))))
    return box
  }

  it('an idle shell requests no import chunk; the first use requests it', async () => {
    vi.stubGlobal('requestIdleCallback', (callback: () => void) => {
      callback()
      return 1
    })
    vi.stubGlobal('cancelIdleCallback', () => {})
    vi.useFakeTimers({ toFake: ['setTimeout'] })
    serve(engine)
    const box = await mountProvider()
    await act(async () => {
      vi.advanceTimersByTime(10_000)
    })
    expect(engineLoads).toBe(0)
    expect(reloaded()).toBe(false)
    vi.useRealTimers()

    act(() => box.queue!.add([file()]))
    await waitFor(() => expect(box.queue!.items[0].state.kind).toBe('ready'))
    expect(engineLoads).toBeGreaterThan(0)
  })

  it('without requestIdleCallback the timer fallback loads nothing either', async () => {
    vi.stubGlobal('requestIdleCallback', undefined)
    vi.useFakeTimers({ toFake: ['setTimeout'] })
    serve(engine)
    await mountProvider()
    await act(async () => {
      vi.advanceTimersByTime(10_000)
    })
    expect(engineLoads).toBe(0)
    vi.useRealTimers()
  })
})

describe('a failed chunk with files queued', () => {
  it.each(BROWSER_WORDING)('a nested chunk failing at conversion says to reconnect and try again (%s), and drops nothing', async (wording) => {
    serve(() => ({ ...engine(), convertAudio: vi.fn().mockRejectedValue(new Error(wording)) }))
    const { result } = await mountQueue()
    act(() => result.current.add([file()]))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('ready'))
    act(() => result.current.send())
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('error'))
    const state = result.current.items[0].state
    expect(state.kind === 'error' && state.message).toBe(await t('import:status.chunkFailed'))
    expect(state.kind === 'error' && state.message).toMatch(/reconnect and try again/i)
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

  it('the worker rejecting with a string (stored as `cause`) is the chunk message, not the Portuguese conversion one', async () => {
    serve(() => ({
      ...engine(),
      convertAudio: vi.fn().mockRejectedValue(
        Object.assign(new Error('A conversão falhou.'), { name: 'MediaConvertError', code: 'failed', cause: 'Failed to fetch dynamically imported module: /assets/ffmpeg-core.wasm' }),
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

  it.each([
    ['offline', 'TypeError: Failed to fetch'],
    ['a 404 of the wasm', 'RuntimeError: Aborted(both async and sync fetching of the wasm failed)'],
  ])('the real conversion with ffmpeg.load() failing (%s) shows the chunk message, not the Portuguese one', async (_name, text) => {
    vi.resetModules()
    vi.doMock('../../app/chunkReload', () => chunkReload)
    vi.doMock('mediabunny', () => ({}))
    vi.doMock('@ffmpeg/ffmpeg', () => ({
      FFFSType: { WORKERFS: 'WORKERFS' },
      FFmpeg: class {
        on() {}
        off() {}
        terminate() {}
        load() {
          return Promise.reject(text)
        }
      },
    }))
    vi.doMock('@ffmpeg/core?url', () => ({ default: '/core.js' }))
    vi.doMock('@ffmpeg/core/wasm?url', () => ({ default: '/core.wasm' }))
    vi.doMock('../../lib/media-convert/webcodecs', () => ({
      probeWithWebCodecs: vi.fn().mockResolvedValue({ hasAudio: true, durationSec: 60, decodable: false }),
      measureOutputDuration: vi.fn().mockResolvedValue(60),
    }))
    vi.doMock('../../upload/multipart', () => ({ runUpload: uploadFile, cancelUpload: vi.fn().mockResolvedValue(undefined) }))
    vi.stubGlobal('isSecureContext', true)
    const { result } = await mountQueue()
    act(() => result.current.add([file()]))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('ready'))
    act(() => result.current.send())
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('error'))
    const state = result.current.items[0].state
    expect(state.kind === 'error' && state.message).toBe(await t('import:status.chunkFailed'))
    vi.doUnmock('mediabunny')
    vi.doUnmock('@ffmpeg/ffmpeg')
    vi.doUnmock('@ffmpeg/core?url')
    vi.doUnmock('@ffmpeg/core/wasm?url')
    vi.doUnmock('../../lib/media-convert/webcodecs')
  })

  it('a genuine conversion error keeps its own message, string cause included', async () => {
    serve(() => ({
      ...engine(),
      convertAudio: vi.fn().mockRejectedValue(
        Object.assign(new Error('A conversão falhou.'), { name: 'MediaConvertError', code: 'failed', cause: 'decoder error: bad frame' }),
      ),
    }))
    const { result } = await mountQueue()
    act(() => result.current.add([file()]))
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('ready'))
    act(() => result.current.send())
    await waitFor(() => expect(result.current.items[0].state.kind).toBe('error'))
    const state = result.current.items[0].state
    expect(state.kind === 'error' && state.message).toBe('A conversão falhou.')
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
  it('tells to reconnect and try again first, and to reload and add the files again only if that fails', () => {
    expect(enImport.status.chunkFailed).toMatch(/reconnect and try again\..*if that fails, reload the page and add the files again/i)
    expect(ptImport.status.chunkFailed).toMatch(/reconecte e tente de novo\..*se falhar, recarregue a página e adicione os arquivos de novo/i)
    expect(enImport.status.chunkFailed).toMatch(/lost on reload/i)
    expect(ptImport.status.chunkFailed).toMatch(/se perdem ao recarregar/i)
  })
})
