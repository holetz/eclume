// Spec 732. The ffmpeg wasm is fetched inside `ffmpeg.load()` (by the core script, not by an `import()`), so its failures
// never carry the browsers' import wording: offline gives the string `TypeError: Failed to fetch`, a 404 gives
// `RuntimeError: Aborted(...)`. Any failure of `load()` is a load failure (`engine-load`), by where it happened; an
// abort still wins and a failure after the load stays a conversion error.
import { describe, expect, it, vi } from 'vitest'
import { MediaConvertError } from './errors'

const behavior = vi.hoisted(() => ({
  load: (): Promise<void> => Promise.resolve(),
  exec: (): Promise<number> => Promise.resolve(0),
}))

vi.mock('@ffmpeg/ffmpeg', () => ({
  FFFSType: { WORKERFS: 'WORKERFS' },
  FFmpeg: class {
    on() {}
    off() {}
    terminate() {}
    load() {
      return behavior.load()
    }
    createDir() {
      return Promise.resolve()
    }
    mount() {
      return Promise.resolve()
    }
    exec() {
      return behavior.exec()
    }
    readFile() {
      return Promise.resolve(new Uint8Array([1]))
    }
  },
}))
vi.mock('@ffmpeg/core?url', () => ({ default: '/core.js' }))
vi.mock('@ffmpeg/core/wasm?url', () => ({ default: '/core.wasm' }))

async function convert(signal?: AbortSignal) {
  const { convertWithFfmpeg } = await import('./ffmpeg')
  const progress = { setRatio: vi.fn() } as never
  return convertWithFfmpeg({ file: new File(['a'], 'a.m4a'), bitrate: 32000, signal, progress })
}

async function failure(signal?: AbortSignal): Promise<MediaConvertError> {
  const error = await convert(signal).then(
    () => null,
    (caught: unknown) => caught,
  )
  expect(error).toBeInstanceOf(MediaConvertError)
  return error as MediaConvertError
}

describe('a failure of ffmpeg.load()', () => {
  it.each([
    ['offline, the wasm fetch', 'TypeError: Failed to fetch'],
    ['a 404 of the wasm', 'RuntimeError: Aborted(both async and sync fetching of the wasm failed)'],
  ])('%s (a string rejection) is a load failure', async (_name, text) => {
    behavior.load = () => Promise.reject(text)
    const error = await failure()
    expect(error.code).toBe('engine-load')
    expect(error.cause).toBe(text)
  })

  it('an Error rejection is a load failure too', async () => {
    behavior.load = () => Promise.reject(new Error('anything at all'))
    expect((await failure()).code).toBe('engine-load')
  })

  it('an abort wins over it', async () => {
    const controller = new AbortController()
    behavior.load = () => {
      controller.abort()
      return Promise.reject('TypeError: Failed to fetch')
    }
    expect((await failure(controller.signal)).code).toBe('aborted')
  })
})

describe('a failure after the load', () => {
  it('a non-zero exit stays a conversion error', async () => {
    behavior.load = () => Promise.resolve()
    behavior.exec = () => Promise.resolve(1)
    expect((await failure()).code).toBe('failed')
  })

  it('a rejection of exec (a string, as the worker gives) stays a conversion error', async () => {
    behavior.load = () => Promise.resolve()
    behavior.exec = () => Promise.reject('RuntimeError: memory access out of bounds')
    expect((await failure()).code).toBe('failed')
  })
})
