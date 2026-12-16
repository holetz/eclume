import { focusManager } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/problem'
import { pollDelay, pollWhile } from './polling'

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

  it('returning to the tab restarts from the initial pace', () => {
    expect(interval(waiting())).toBe(3000)
    vi.advanceTimersByTime(400_000)
    expect(interval(waiting())).toBe(30_000)
    focusManager.setFocused(false)
    focusManager.setFocused(true)
    expect(interval(waiting())).toBe(3000)
  })
})
