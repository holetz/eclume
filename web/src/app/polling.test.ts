import { focusManager, QueryClient, QueryObserver } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/problem'
import { createQueryClient } from './queryClient'
import { pollDelay, pollWhile } from './polling'

const REAL_NOW = Date.now()

beforeEach(() => {
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-10-01T12:00:00Z'))
})

afterEach(() => {
  vi.useRealTimers()
  focusManager.setFocused(undefined)
})

const waiting = (status = 'success') => ({ queryHash: '["job"]', state: { data: { busy: true }, status } })
const interval = pollWhile<{ busy: boolean }>((data) => data?.busy ?? false, 3000)

describe('polling pace', () => {
  it('stays at the initial pace for 2 min and then doubles every minute up to 30 s', () => {
    expect(pollDelay(3000, 0)).toBe(3000)
    expect(pollDelay(3000, 119_999)).toBe(3000)
    expect(pollDelay(3000, 120_000)).toBe(6000)
    expect(pollDelay(3000, 180_000)).toBe(12_000)
    expect(pollDelay(3000, 240_000)).toBe(24_000)
    expect(pollDelay(3000, 300_000)).toBe(30_000)
    expect(pollDelay(3000, 3_600_000)).toBe(30_000)
  })

  it('counts the wait from the first read, stops on a client error and when the job ends', () => {
    expect(interval(waiting())).toBe(3000)
    vi.advanceTimersByTime(150_000)
    expect(interval(waiting())).toBe(6000)
    expect(interval({ ...waiting('error'), state: { ...waiting('error').state, error: new ApiError(404, null) } })).toBe(false)
    // After the error, the wait restarts from the initial pace.
    expect(interval(waiting())).toBe(3000)
    expect(interval({ queryHash: '["job"]', state: { data: { busy: false }, status: 'success' } })).toBe(false)
  })

  it('a network failure or a 5xx keeps polling and a 4xx stops', () => {
    const failed = (error: unknown) => ({
      queryHash: '["job"]',
      state: { data: { busy: true }, status: 'error', error },
    })
    expect(interval(failed(new TypeError('Failed to fetch')))).toBe(3000)
    expect(interval(failed(new ApiError(502, null)))).toBe(3000)
    expect(interval(failed(new ApiError(404, null)))).toBe(false)
    expect(interval(failed(new ApiError(401, null)))).toBe(false)
  })

  it('a first load that fails transiently keeps polling at the growing pace, and a 4xx stops', () => {
    const first = (error: unknown) => ({
      queryHash: '["first"]',
      state: { data: undefined, status: 'error', error },
    })
    expect(interval(first(new ApiError(503, null)))).toBe(3000)
    expect(interval(first(new TypeError('Failed to fetch')))).toBe(3000)
    vi.advanceTimersByTime(400_000)
    expect(interval(first(new ApiError(503, null)))).toBe(30_000)
    expect(interval(first(new ApiError(404, null)))).toBe(false)
  })

  it('keeps the growing pace through a transient failure', () => {
    const failed = { queryHash: '["job"]', state: { data: { busy: true }, status: 'error', error: new ApiError(503, null) } }
    expect(interval(failed)).toBe(3000)
    vi.advanceTimersByTime(400_000)
    expect(interval(failed)).toBe(30_000)
  })

  it('a 429 keeps reading at the slowest pace, never faster, while a 404 stops', () => {
    const limited = (data: { busy: boolean } | undefined, error: ApiError) => ({ queryHash: '["limited"]', state: { data, status: 'error', error } })
    expect(interval(limited({ busy: true }, new ApiError(429, null)))).toBe(30_000)
    expect(interval(limited({ busy: false }, new ApiError(429, null)))).toBe(30_000)
    expect(interval(limited(undefined, new ApiError(429, null)))).toBe(30_000)
    expect(interval(limited({ busy: true }, new ApiError(404, null)))).toBe(false)
  })

  it('returning to the tab restarts from the initial pace', () => {
    expect(interval(waiting())).toBe(3000)
    vi.advanceTimersByTime(400_000)
    expect(interval(waiting())).toBe(30_000)
    focusManager.setFocused(false)
    focusManager.setFocused(true)
    expect(interval(waiting())).toBe(3000)
  })
})

// The real query client: each read of a query with no data puts it back to `pending`, which a fixed `error` state
// never shows (#713).
describe('polling pace through the real query client', () => {
  /** The reads a failing 503 query makes in `minutes`, with or without data loaded first. */
  async function reads(minutes: number, loaded: boolean) {
    // The helper keeps the last focus restart, which the earlier tests leave at real time: start the clock after it.
    vi.setSystemTime(REAL_NOW + 3_600_000)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    let calls = 0
    const observer = new QueryObserver(client, {
      queryKey: [loaded ? 'loaded' : 'first'],
      queryFn: async () => {
        calls += 1
        if (loaded && calls === 1) return { busy: true }
        throw new ApiError(503, null)
      },
      refetchInterval: pollWhile<{ busy: boolean }>((data) => data?.busy ?? false, 3000),
    })
    const unsubscribe = observer.subscribe(() => {})
    await vi.advanceTimersByTimeAsync(minutes * 60_000)
    unsubscribe()
    client.clear()
    return calls
  }

  it('a first load that keeps failing with a 503 slows down to the pace of a loaded one', async () => {
    const loaded = await reads(20, true)
    const first = await reads(20, false)
    // From 400 reads (3 s for 20 min) down to the same few dozen.
    expect(loaded).toBeLessThan(120)
    expect(Math.abs(first - loaded)).toBeLessThanOrEqual(3)
  })

  /** Runs `queryFn` answers (a 503 or a busy recording) under an observer and counts the reads in the last minute. */
  async function lastMinute(key: string, script: (calls: number) => 'busy' | 'down', run: (observe: () => () => void, advance: (m: number) => Promise<void>) => Promise<void>) {
    vi.setSystemTime(REAL_NOW + 7_200_000)
    const client = createQueryClient({ retry: false })
    let calls = 0
    const at: number[] = []
    const observe = () => {
      const observer = new QueryObserver(client, {
        queryKey: [key],
        queryFn: async () => {
          calls += 1
          at.push(Date.now())
          if (script(calls) === 'down') throw new ApiError(503, null)
          return { busy: true }
        },
        refetchInterval: pollWhile<{ busy: boolean }>((data) => data?.busy ?? false, 3000),
      })
      return observer.subscribe(() => {})
    }
    await run(observe, async (minutes) => void (await vi.advanceTimersByTimeAsync(minutes * 60_000)))
    const end = Date.now()
    client.clear()
    return at.filter((time) => time > end - 60_000).length
  }

  it('a read that succeeds after an outage restarts the pace of a busy recording', async () => {
    // Busy, then 10 min of 503 (the pace grows to 30 s), then busy again: read every 3 s, not every 30 s.
    let down = false
    const reads = await lastMinute('recovered', () => (down ? 'down' : 'busy'), async (observe, advance) => {
      observe()
      await advance(0.1)
      down = true
      await advance(10)
      down = false
      await advance(2)
    })
    expect(reads).toBeGreaterThan(12)
  })

  it('leaving the page and coming back starts the wait over', async () => {
    const reads = await lastMinute('left', () => 'down', async (observe, advance) => {
      const leave = observe()
      await advance(10)
      leave()
      await advance(5)
      observe()
      await advance(1)
    })
    expect(reads).toBeGreaterThan(12)
  })
})
