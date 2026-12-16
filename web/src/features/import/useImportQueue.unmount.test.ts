// Spec 742. A queue that unmounts (the shell goes away when the account of the tab changes) stops for good: the file being
// sent is aborted and the files still waiting are never converted or uploaded, StrictMode's double mount included, while
// a queue that stays mounted goes on to the next file.
import { QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import { createElement, StrictMode, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createQueryClient } from '../../app/queryClient'
import { convertAudio, probeMedia, readRecordedAt } from '../../lib/media-convert'
import { cancelUpload, runUpload } from '../../upload/multipart'
import { useImportQueue } from './useImportQueue'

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

const converted = { blob: new Blob(['x']), sha256: 'sha', durationSec: 60, engine: 'webcodecs' as const }
const files = (...names: string[]) => names.map((name) => new File(['a'], name, { lastModified: 1_790_000_000_000 }))

let client = createQueryClient({ retry: false })
function plain({ children }: { children: ReactNode }) {
  return createElement(QueryClientProvider, { client }, children)
}
function strict({ children }: { children: ReactNode }) {
  return createElement(StrictMode, null, createElement(QueryClientProvider, { client }, children))
}

beforeEach(() => {
  client = createQueryClient({ retry: false })
  vi.mocked(probeMedia).mockResolvedValue({ durationSec: 60, hasAudio: true, estimatedBytes: 1, engine: 'webcodecs' })
  vi.mocked(readRecordedAt).mockResolvedValue({ at: new Date('2026-09-19T14:02:00Z'), source: 'metadata', precision: 'minute', detail: 'x' })
  vi.mocked(cancelUpload).mockResolvedValue(undefined)
  vi.mocked(runUpload).mockResolvedValue({ recordingId: 'rec', deduplicated: false })
})
afterEach(() => vi.clearAllMocks())

describe.each([
  ['plain', plain],
  ['StrictMode', strict],
])('a queue with two files sent (%s)', (_name, wrapper) => {
  async function sentTwo() {
    let release!: (value: typeof converted) => void
    // The first conversion ignores the abort and finishes later, the worst case for the next file.
    vi.mocked(convertAudio).mockImplementationOnce(() => new Promise((resolve) => (release = resolve)))
    vi.mocked(convertAudio).mockResolvedValue(converted)
    const hook = renderHook(() => useImportQueue(), { wrapper })
    act(() => hook.result.current.add(files('one.m4a', 'two.m4a')))
    await waitFor(() => expect(hook.result.current.items.every((item) => item.state.kind === 'ready')).toBe(true))
    act(() => hook.result.current.send())
    await waitFor(() => expect(convertAudio).toHaveBeenCalledTimes(1))
    return { hook, release: () => release(converted) }
  }

  it('unmounting stops it: no conversion of the second file and no upload of either', async () => {
    const { hook, release } = await sentTwo()
    hook.unmount()
    await act(async () => {
      release()
      await new Promise((resolve) => setTimeout(resolve, 30))
    })
    expect(convertAudio).toHaveBeenCalledTimes(1)
    expect(runUpload).not.toHaveBeenCalled()
  })

  it('staying mounted, it goes on to the second file', async () => {
    const { hook, release } = await sentTwo()
    await act(async () => {
      release()
      await new Promise((resolve) => setTimeout(resolve, 30))
    })
    await waitFor(() => expect(hook.result.current.items.every((item) => item.state.kind === 'done')).toBe(true))
    expect(convertAudio).toHaveBeenCalledTimes(2)
    expect(runUpload).toHaveBeenCalledTimes(2)
  })
})
