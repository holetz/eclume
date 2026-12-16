// Spec 739. After a cancel, nothing that arrives late (progress, result or error, from the conversion or the upload)
// changes the item: it stays canceled, can be removed, stops counting as unsent, and the next file goes on. A new try of
// the same file never receives the old run's progress.
import { QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createQueryClient } from '../../app/queryClient'
import { convertAudio, probeMedia, readRecordedAt } from '../../lib/media-convert'
import { cancelUpload, runUpload, type UploadOptions } from '../../upload/multipart'
import { hasUnsent, useImportQueue } from './useImportQueue'

vi.mock('../../lib/media-convert', async (original) => ({
  ...(await original<typeof import('../../lib/media-convert')>()),
  convertAudio: vi.fn(),
  probeMedia: vi.fn(),
  readRecordedAt: vi.fn(),
}))
vi.mock('../../upload/multipart', async (original) => ({
  ...(await original<typeof import('../../upload/multipart')>()),
  runUpload: vi.fn(),
  cancelUpload: vi.fn(),
}))

type ConvertOptions = { onProgress?: (progress: { ratio: number }) => void }

const converted = { blob: new Blob(['x']), sha256: 'sha', durationSec: 60, engine: 'webcodecs' as const }
const files = (...names: string[]) => names.map((name) => new File(['a'], name, { lastModified: 1_790_000_000_000 }))

let client = createQueryClient({ retry: false })
function wrapper({ children }: { children: ReactNode }) {
  return createElement(QueryClientProvider, { client }, children)
}

async function ready(...names: string[]) {
  const hook = renderHook(() => useImportQueue(), { wrapper })
  act(() => hook.result.current.add(files(...names)))
  await waitFor(() => expect(hook.result.current.items.every((item) => item.state.kind === 'ready')).toBe(true))
  return hook
}

beforeEach(() => {
  client = createQueryClient({ retry: false })
  vi.mocked(probeMedia).mockResolvedValue({ durationSec: 60, hasAudio: true, estimatedBytes: 1, engine: 'webcodecs' })
  vi.mocked(readRecordedAt).mockResolvedValue({ at: new Date('2026-09-19T14:02:00Z'), source: 'metadata', precision: 'minute', detail: 'x' })
  vi.mocked(cancelUpload).mockResolvedValue(undefined)
})
afterEach(() => vi.clearAllMocks())

describe('a canceled conversion', () => {
  async function cancelDuringConversion(finish: 'progress' | 'result' | 'error') {
    let options: ConvertOptions | undefined
    let settle!: { resolve: (value: typeof converted) => void; reject: (error: unknown) => void }
    vi.mocked(convertAudio).mockImplementationOnce((_file, given) => {
      options = given as ConvertOptions
      return new Promise((resolve, reject) => {
        settle = { resolve, reject }
      })
    })
    vi.mocked(convertAudio).mockResolvedValue(converted)
    vi.mocked(runUpload).mockResolvedValue({ recordingId: 'rec-2', deduplicated: false })
    const hook = await ready('one.m4a', 'two.m4a')
    act(() => hook.result.current.send())
    await waitFor(() => expect(options).toBeDefined())
    act(() => options?.onProgress?.({ ratio: 0.01 }))
    const id = hook.result.current.items[0].id
    act(() => hook.result.current.cancel(id))
    expect(hook.result.current.items[0].state.kind).toBe('canceled')
    await act(async () => {
      if (finish === 'progress') {
        options?.onProgress?.({ ratio: 0.5 })
        settle.reject(new DOMException('Import cancelled.', 'AbortError')) // the engine stops, a moment late
      }
      if (finish === 'result') settle.resolve(converted)
      if (finish === 'error') settle.reject(new Error('late failure'))
      await Promise.resolve()
    })
    return { hook, id, options: options as ConvertOptions, settle }
  }

  it.each(['progress', 'result', 'error'] as const)('stays canceled when a late %s arrives, can be removed, and the next file goes on', async (finish) => {
    const { hook, id } = await cancelDuringConversion(finish)
    expect(hook.result.current.items[0].state.kind).toBe('canceled')
    expect(hook.result.current.sending && hook.result.current.items[1].state.kind === 'converting').toBe(false) // never the canceled one
    await waitFor(() => expect(hook.result.current.items[1].state.kind).toBe('done'))
    expect(hook.result.current.items[0].state.kind).toBe('canceled')
    expect(hasUnsent(hook.result.current.items)).toBe(false)
    act(() => hook.result.current.remove(id))
    expect(hook.result.current.items).toHaveLength(1)
    // a late result must not start an upload for the canceled file
    expect(vi.mocked(runUpload)).toHaveBeenCalledTimes(1)
  })

  it('a new try of the same file does not receive the old run’s progress', async () => {
    const { hook, id, options: oldOptions } = await cancelDuringConversion('progress')
    await waitFor(() => expect(hook.result.current.items[1].state.kind).toBe('done'))
    let freshOptions: ConvertOptions | undefined
    vi.mocked(convertAudio).mockImplementationOnce((_file, given) => {
      freshOptions = given as ConvertOptions
      return new Promise(() => {})
    })
    act(() => hook.result.current.retry(id))
    await waitFor(() => expect(freshOptions).toBeDefined())
    act(() => freshOptions?.onProgress?.({ ratio: 0.2 }))
    act(() => oldOptions.onProgress?.({ ratio: 0.9 }))
    expect(hook.result.current.items[0].state).toEqual({ kind: 'converting', ratio: 0.2 })
  })
})

describe('a canceled upload', () => {
  async function cancelDuringUpload(finish: 'progress' | 'result' | 'error') {
    let options: UploadOptions | undefined
    let settle!: { resolve: (value: { recordingId: string; deduplicated: boolean }) => void; reject: (error: unknown) => void }
    vi.mocked(convertAudio).mockResolvedValue(converted)
    vi.mocked(runUpload).mockImplementationOnce((_input, given) => {
      options = given
      given?.onCreated?.('upload-1')
      return new Promise((resolve, reject) => {
        settle = { resolve, reject }
      })
    })
    vi.mocked(runUpload).mockResolvedValue({ recordingId: 'rec-2', deduplicated: false })
    const hook = await ready('one.m4a', 'two.m4a')
    act(() => hook.result.current.send())
    await waitFor(() => expect(options).toBeDefined())
    const id = hook.result.current.items[0].id
    act(() => hook.result.current.cancel(id))
    await act(async () => {
      if (finish === 'progress') {
        options?.onProgress?.({ uploadedBytes: 1, totalBytes: 2 } as never)
        settle.reject(new DOMException('Import cancelled.', 'AbortError'))
      }
      if (finish === 'result') settle.resolve({ recordingId: 'late', deduplicated: false })
      if (finish === 'error') settle.reject(new Error('late failure'))
      await Promise.resolve()
    })
    return { hook, id }
  }

  it.each(['progress', 'result', 'error'] as const)('stays canceled when a late %s arrives and the next file goes on', async (finish) => {
    const { hook, id } = await cancelDuringUpload(finish)
    expect(hook.result.current.items[0].state.kind).toBe('canceled')
    await waitFor(() => expect(hook.result.current.items[1].state.kind).toBe('done'))
    expect(hook.result.current.items[0].state.kind).toBe('canceled')
    expect(hasUnsent(hook.result.current.items)).toBe(false)
    act(() => hook.result.current.remove(id))
    expect(hook.result.current.items).toHaveLength(1)
    expect(vi.mocked(cancelUpload)).toHaveBeenCalledWith('upload-1')
  })
})
