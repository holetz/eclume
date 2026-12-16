// One polling pace for every job wait (library, recording, summary, chats, preview, link code):
// the initial interval for the first 2 min, then doubling every minute up to 30 s, and nothing
// while the read is in error. Returning to the tab or the network coming back restarts from the
// initial pace; the refetch on focus and `refetchOnReconnect` resume the query that stopped on error.
import { focusManager, onlineManager } from '@tanstack/react-query'
import { ApiError } from '../api/problem'

export const GROW_AFTER_MS = 2 * 60_000
const STEP_MS = 60_000
export const MAX_POLL_MS = 30_000

/** What the helper reads from the query: the same shape as React Query's `Query`. */
interface PolledQuery<T> {
  queryHash: string
  state: { data: T | undefined; status: string; error?: unknown }
}

/** A failure a later read can outlive: a network failure or a 5xx, never a 4xx. */
export function isTransient(error: unknown): boolean {
  return !(error instanceof ApiError && error.status < 500)
}

/**
 * The 4xx error (not found, forbidden...) the query is in, else `null`. The query cache keeps it through a later
 * transient failure and drops the data it took away (`queryClient.ts`), so the screen reads it from the query itself.
 */
export function refusalOf(query: { isError: boolean; error: unknown }): unknown {
  return query.isError && !isTransient(query.error) && !isLimited(query.error) ? query.error : null
}

/** A 429 is neither a refusal nor a stop: the content stays and the read goes on at the slowest pace. */
const isLimited = (error: unknown) => (error as { status?: number } | null)?.status === 429

/**
 * A streak of failed reads at least this long is an outage: the read that ends it starts the wait over. A failed read
 * among successes, or two in a row, is not: the pace the wait has grown to stays.
 */
export const OUTAGE_MS = 90_000

/** Per query: when its wait started, and when the current streak of failed reads began (absent while reads succeed). */
const waitingSince = new Map<string, { since: number; failedAt?: number }>()

/** The page was left (the query has no observer left): the next wait starts over. */
export const forgetWait = (queryHash: string) => waitingSince.delete(queryHash)
let restartedAt = 0

function restart() {
  restartedAt = Date.now()
}
focusManager.subscribe((focused) => focused && restart())
onlineManager.subscribe((online) => online && restart())

/** The interval after `elapsed` ms of waiting, starting from `initialMs`. */
export function pollDelay(initialMs: number, elapsed: number): number {
  if (elapsed < GROW_AFTER_MS) return initialMs
  const doublings = 1 + Math.floor((elapsed - GROW_AFTER_MS) / STEP_MS)
  return Math.min(MAX_POLL_MS, initialMs * 2 ** doublings)
}

/**
 * The `refetchInterval` of a query waiting on a job: re-reads while `isWaiting(data)` holds,
 * at the `pollDelay` pace through a transient error (a first load that failed included), and stops on a
 * client error (4xx).
 */
export function pollWhile<T>(
  isWaiting: (data: T | undefined) => boolean,
  initialMs: number,
) {
  return (query: PolledQuery<T>): number | false => {
    const { status, error } = query.state
    // Only a client error (4xx) stops the wait: a network failure or a 5xx (a server restart) keeps
    // the pace until a read succeeds.
    const limited = isLimited(error)
    const stopsOnError = status === 'error' && !isTransient(error) && !limited
    // A first load that failed transiently has no data to say it is waiting: it still reads again, at the
    // same pace, so the screen recovers by itself.
    const retriesFirstLoad = status === 'error' && (query.state.data === undefined || limited)
    // A first load that failed goes back to `pending` for each read: the wait it counts is still the same one, kept
    // until a read succeeds or a client error ends it.
    if (status === 'pending' && query.state.data === undefined && waitingSince.has(query.queryHash)) return false
    if (stopsOnError || (!retriesFirstLoad && !isWaiting(query.state.data))) {
      waitingSince.delete(query.queryHash)
      return false
    }
    const now = Date.now()
    const wait = waitingSince.get(query.queryHash)
    // A read that succeeds once an outage is over starts the wait over: the pace the outage grew does not outlive it.
    // An isolated failure is not an outage (`OUTAGE_MS`): the pace stays.
    const over = status === 'success' && wait?.failedAt !== undefined && now - wait.failedAt >= OUTAGE_MS
    const since = Math.max(!wait || over ? now : wait.since, restartedAt)
    const failedAt = status === 'error' ? (wait?.failedAt ?? now) : status === 'success' ? undefined : wait?.failedAt
    waitingSince.set(query.queryHash, { since, failedAt })
    return pollDelay(initialMs, limited ? Infinity : now - since)
  }
}

/** The exponential backoff: `baseMs` doubling on each unchanged read, up to `maxMs`. */
export function backoffDelay(baseMs: number, maxMs: number, unchanged: number): number {
  return Math.min(maxMs, baseMs * 2 ** unchanged)
}

interface WatchedQuery<T> {
  queryHash: string
  state: { data: T | undefined; dataUpdatedAt: number }
}

/**
 * The `refetchInterval` of a service status query (admin Health): `baseMs` while the data's
 * `signature` changes, doubling on each identical read up to `maxMs`. The `signature` leaves out what
 * always fluctuates (clock, latency). Returning to the tab or the network coming back restarts from `baseMs`.
 */
export function backoffWhileUnchanged<T>(baseMs: number, maxMs: number, signature: (data: T) => string) {
  const seen = new Map<string, { at: number; sig: string; unchanged: number }>()
  let resetAt = 0
  const reset = () => {
    resetAt = Date.now()
  }
  focusManager.subscribe((focused) => focused && reset())
  onlineManager.subscribe((online) => online && reset())
  return (query: WatchedQuery<T>): number => {
    const { data, dataUpdatedAt } = query.state
    if (data === undefined) return baseMs
    const known = seen.get(query.queryHash)
    if (known?.at === dataUpdatedAt) {
      // Same read (rescheduling with no new data): the interval does not change.
      return backoffDelay(baseMs, maxMs, dataUpdatedAt < resetAt ? 0 : known.unchanged)
    }
    const sig = signature(data)
    const unchanged = known && known.sig === sig && known.at >= resetAt ? known.unchanged + 1 : 0
    seen.set(query.queryHash, { at: dataUpdatedAt, sig, unchanged })
    return backoffDelay(baseMs, maxMs, unchanged)
  }
}
