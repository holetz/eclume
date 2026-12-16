import { QueryCache, QueryClient, type Query } from '@tanstack/react-query'
import { ApiError } from '../api/problem'
import { forgetWait } from './polling'

/** The refusal each recording, summary or transcript query last got, for as long as no read succeeded since. */
const refusals = new WeakMap<Query<unknown, unknown>, unknown>()

/**
 * A recording that is gone (403, 404, 410) takes its content with it. React Query keeps `data` under an error and
 * replaces the error with the next one, so a later 5xx, or reopening the page during an outage, would bring back
 * what the refusal took away. The query drops its data and keeps the refusal until a read succeeds; a recording
 * drops its summary, fields, markers, chat and transcript too. Restored later, the next read fills it again.
 */
function keepRefusal(cache: QueryCache, error: unknown, query: Query<unknown, unknown>) {
  const [root, id, sub] = query.queryKey
  if (root !== 'recording' && root !== 'transcript') return
  if (error instanceof ApiError && [403, 404, 410].includes(error.status)) {
    refusals.set(query, error)
    const recording = root === 'recording' && sub === undefined
    const transcript = recording ? (query.state.data as { transcript_id?: string | null } | undefined)?.transcript_id : null
    query.setState({ data: undefined, dataUpdatedAt: 0 })
    if (!recording) return
    for (const other of cache.findAll()) {
      const [otherRoot, otherId] = other.queryKey
      const owned = (otherRoot === 'recording' && otherId === id) || (otherRoot === 'transcript' && otherId === transcript)
      if (other !== query && owned) cache.remove(other)
    }
  } else if (refusals.has(query)) {
    query.setState({ error: refusals.get(query) })
  }
}

export function createQueryClient(options: { retry?: boolean } = {}) {
  const cache: QueryCache = new QueryCache({
    onError: (error, query) => keepRefusal(cache, error, query),
    onSuccess: (_data, query) => void refusals.delete(query),
  })
  cache.subscribe((event) => {
    if (event.type === 'observerRemoved' && !event.query.getObserversCount()) forgetWait(event.query.queryHash)
  })
  return new QueryClient({
    queryCache: cache,
    defaultOptions: {
      queries: {
        // A client error (4xx) does not improve on retry; a network failure and a 5xx do.
        retry:
          options.retry === false
            ? false
            : (count, error) => !(error instanceof ApiError && error.status < 500) && count < 2,
        refetchOnWindowFocus: false,
        staleTime: 10_000,
      },
    },
  })
}
