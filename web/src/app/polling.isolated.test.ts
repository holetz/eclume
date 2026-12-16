// The wait pace through isolated errors (#725): one failed read among successes keeps the pace, while the end of a
// real outage and leaving the page still restart it. Real query client and observer, fake timers.
import { QueryObserver } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/problem'
import { pollWhile } from './polling'
import { createQueryClient } from './queryClient'

const REAL_NOW = Date.now()

beforeEach(() => {
  vi.useFakeTimers()
  vi.setSystemTime(new Date(REAL_NOW + 7_200_000))
})
afterEach(() => vi.useRealTimers())

/** Reads a busy job for `minutes` and returns the reads made in the last `lastMinutes`; `down(call)` makes a read fail with a 503. */
async function readsInTheEnd(key: string, minutes: number, lastMinutes: number, down: (call: number) => boolean) {
  const client = createQueryClient({ retry: false })
  let calls = 0
  const at: number[] = []
  const observer = new QueryObserver(client, {
    queryKey: [key],
    queryFn: async () => {
      calls += 1
      at.push(Date.now())
      if (down(calls)) throw new ApiError(503, null)
      return { busy: true }
    },
    refetchInterval: pollWhile<{ busy: boolean }>((data) => data?.busy ?? false, 3000),
  })
  const unsubscribe = observer.subscribe(() => {})
  await vi.advanceTimersByTimeAsync(minutes * 60_000)
  const end = Date.now()
  unsubscribe()
  client.clear()
  return at.filter((time) => time > end - lastMinutes * 60_000).length
}

describe('isolated errors do not restart the pace', () => {
  it('one 503 in every 10 reads over 40 min reads as slowly at the end as no 503 at all', async () => {
    const clean = await readsInTheEnd('clean', 40, 10, () => false)
    const flaky = await readsInTheEnd('flaky', 40, 10, (call) => call % 10 === 0)
    // 30 s pace: about 20 reads in 10 minutes. The restart on every success made it about 200.
    expect(clean).toBeLessThanOrEqual(22)
    expect(flaky).toBeLessThanOrEqual(clean + 4)
  })

  it('two failed reads in a row do not restart it either', async () => {
    const reads = await readsInTheEnd('pairs', 40, 10, (call) => call % 10 === 0 || call % 10 === 1)
    expect(reads).toBeLessThanOrEqual(26)
  })

  it('the end of a real outage still restarts it', async () => {
    let outage = false
    const client = createQueryClient({ retry: false })
    const at: number[] = []
    const observer = new QueryObserver(client, {
      queryKey: ['outage'],
      queryFn: async () => {
        at.push(Date.now())
        if (outage) throw new ApiError(503, null)
        return { busy: true }
      },
      refetchInterval: pollWhile<{ busy: boolean }>((data) => data?.busy ?? false, 3000),
    })
    const unsubscribe = observer.subscribe(() => {})
    await vi.advanceTimersByTimeAsync(6_000)
    outage = true
    await vi.advanceTimersByTimeAsync(10 * 60_000)
    outage = false
    await vi.advanceTimersByTimeAsync(2 * 60_000)
    const end = Date.now()
    unsubscribe()
    client.clear()
    expect(at.filter((time) => time > end - 60_000).length).toBeGreaterThan(12)
  })
})
