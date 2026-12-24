import { type Answer, type Fetch, call } from './api.ts'
import type { Database, Tx } from './db.ts'
import type { Connection, Problem, Track } from './model.ts'
import { MIN_PART_BYTES, PART_BYTES, repack } from './pack.ts'

export interface OutboxOptions {
  db: Database
  fetch: Fetch
  now: () => number
  /** The browser still allows requests to the server. */
  allowed: (origin: string) => Promise<boolean>
  /** Called between requests, so a long track is not cut by the worker's idle limit. */
  beat?: () => void
}

const FIRST_WAIT_MS = 30_000
const LONGEST_WAIT_MS = 30 * 60_000
/** Tracks with no recording leave the server after 7 days, so a full account clears by itself. */
const FULL_WAIT_MS = 6 * 3600_000
const OUTCOMES = 10

/** What to do after a request: go on with the track, take the next one, or leave the server alone. */
type Next = 'again' | 'next' | 'stop'

const iso = (at: number) => new Date(at).toISOString()

/** Sends finished tracks to the server of the connection, one request at a time, until it confirms them. */
export class Outbox {
  private readonly o: OutboxOptions
  private running: Promise<void> | null = null
  private again = false
  private abort = new AbortController()

  constructor(options: OutboxOptions) {
    this.o = options
  }

  /** Sends what is due. A second call while one runs joins it, and what is new goes in the same run. */
  flush(): Promise<void> {
    this.again = true
    this.running ??= (async () => {
      while (this.again) {
        this.again = false
        await this.pass()
      }
    })().finally(() => {
      this.running = null
    })
    return this.running
  }

  /** The connection changed: the request in progress is given up, and nothing more goes to the old one. */
  interrupt(): void {
    this.abort.abort()
    this.abort = new AbortController()
  }

  private async pass(): Promise<void> {
    const tried = new Set<string>()
    for (;;) {
      const next = await this.o.db.run('readonly', async (tx) => {
        const connection = await tx.setting('connection')
        if (!connection || connection.rejected) return null
        const due = (await tx.all('tracks'))
          .filter((t) => t.key === connection.key && !tried.has(t.id) && !t.stopped && t.nextAt <= this.o.now())
          .sort((a, b) => a.endedAt - b.endedAt)[0]
        return due ? { connection, id: due.id } : null
      })
      if (!next) return
      if (!(await this.o.allowed(next.connection.origin))) {
        await this.hold(next.connection.key, 'permission', 0)
        return
      }
      tried.add(next.id)
      if ((await this.deliver(next.connection, next.id)) === 'stop') return
    }
  }

  private async deliver(connection: Connection, id: string): Promise<'next' | 'stop'> {
    const { signal } = this.abort
    for (;;) {
      this.o.beat?.()
      const step = await this.o.db.run('readwrite', async (tx) => {
        const track = await tx.get('tracks', id)
        const current = await tx.setting('connection')
        // The connection may have changed since, here or in the worker of an updated extension.
        if (!track || track.stopped || current?.token !== connection.token) return null
        if (!track.started) tx.put('tracks', { ...track, started: true })
        const number = track.confirmed + 1
        const part = track.opened && number <= track.parts ? await tx.get('parts', [id, number]) : undefined
        return { track, part }
      })
      if (!step) return 'next'
      if (signal.aborted) return 'stop'
      const { track, part } = step
      const base = `/meeting-tracks/${track.uuid}`
      const send = (method: 'PUT' | 'POST' | 'DELETE', path: string, body?: unknown) =>
        call(this.o.fetch, { origin: connection.origin, token: connection.token, method, path, body, signal }, this.o.now())

      if (track.deleting) {
        const answer = await send('DELETE', base)
        if (signal.aborted) return 'stop'
        // Only the server's own words count: the page of an access portal also answers 200, and a proxy 404.
        if ((answer.kind === 'ok' && answer.status === 204) || (answer.kind === 'error' && answer.status === 404 && answer.code !== '')) {
          await this.o.db.run('readwrite', async (tx) => remove(tx, id))
          return 'next'
        }
        // A refused token stops everything. Any other failure is of this deletion alone: calls that wait to
        // be sent go on, and find out by themselves when the server is away.
        if (answer.kind === 'error' && answer.code !== '' && (answer.status === 401 || answer.status === 403)) return this.reject(connection)
        await this.set(track, { ...this.later(track, answer), problem: unanswered(answer) ? 'network' : 'busy' })
        return 'next'
      }

      const start = { platform: track.platform, title: track.title, started_at: iso(track.startedAt) }
      const answer = !track.opened
        ? await send('PUT', base, start)
        : part
          ? await send('PUT', `${base}/parts/${part.number}`, { turns: part.turns })
          : await send('POST', `${base}/complete`, { ended_at: iso(track.endedAt), parts: track.parts })
      if (signal.aborted) return 'stop'
      const closing = track.opened && !part
      // Only the API's own answer counts: a login page of the network also answers 200.
      const confirmed = answer.kind === 'ok' && answer.body['id'] === track.uuid
      if (!confirmed) {
        const next = await this.failed(connection, track, answer)
        if (next !== 'again') return next
        continue
      }
      const finished = await this.o.db.run('readwrite', async (tx) => {
        const now = await tx.get('tracks', id)
        if (!now || now.deleting) return false
        if (closing) {
          remove(tx, id)
          await finish(tx, now)
          return true
        }
        tx.put('tracks', { ...now, opened: true, confirmed: part ? part.number : 0, problem: null, attempts: 0 })
        return false
      })
      if (finished) return 'next'
    }
  }

  /** Records why a request was not confirmed. */
  private async failed(connection: Connection, track: Track, answer: Answer): Promise<Next> {
    const wait = waitOf(track)
    if (unanswered(answer)) return this.hold(track.key, 'network', wait)
    if (answer.kind === 'ok') return this.hold(track.key, 'busy', wait)
    const { status, code, retryAfterMs } = answer
    // Without a code it is not the server that refuses, but something on the way. Only a size limit is real there.
    if (code === '' && status !== 413) return this.hold(track.key, 'busy', Math.max(wait, retryAfterMs ?? 0))
    if (status === 401 || status === 403) return this.reject(connection)
    if (status === 429 || status >= 500 || status === 408) return this.hold(track.key, 'busy', Math.max(wait, retryAfterMs ?? 0))
    if (status === 413) return this.shrink(track)
    // The server no longer has the track, or not all of it: it is sent from the start, after a wait.
    if (status === 404 || code === 'parts_missing') return this.set(track, { opened: false, confirmed: 0, attempts: track.attempts + 1, nextAt: this.o.now() + wait, problem: 'busy' })
    if (code === 'track_limit') return this.set(track, { attempts: track.attempts + 1, nextAt: this.o.now() + FULL_WAIT_MS, problem: 'track_limit' })
    if (code === 'track_closed') return this.set(track, { stopped: true, problem: 'closed' })
    return this.set(track, { stopped: true, problem: 'refused' })
  }

  /** The server refused the token: everything waits for the person to connect again. */
  private async reject(connection: Connection): Promise<'stop'> {
    await this.o.db.run('readwrite', async (tx) => {
      const current = await tx.setting('connection')
      if (current?.token === connection.token) tx.set('connection', { ...current, rejected: true })
    })
    return this.hold(connection.key, 'rejected', 0)
  }

  private later(track: Track, answer: Answer): Pick<Track, 'attempts' | 'nextAt'> {
    const asked = answer.kind === 'error' ? (answer.retryAfterMs ?? 0) : 0
    return { attempts: track.attempts + 1, nextAt: this.o.now() + Math.max(waitOf(track), asked) }
  }

  /** This track waits or stops; the others go on. */
  private async set(track: Track, change: Partial<Track>): Promise<Next> {
    return this.o.db.run('readwrite', async (tx) => {
      const now = await tx.get('tracks', track.id)
      // Deleted while this answer was on its way: what matters now is the deletion.
      if (now?.deleting && !track.deleting) return 'again'
      if (now) tx.put('tracks', { ...now, ...change })
      return 'next'
    })
  }

  /** The server cannot take anything now: every track for it waits. */
  private async hold(key: string, problem: Problem, wait: number): Promise<'stop'> {
    await this.o.db.run('readwrite', async (tx) => {
      const nextAt = this.o.now() + wait
      for (const track of await tx.all('tracks')) {
        if (track.key !== key || track.stopped) continue
        tx.put('tracks', { ...track, problem, attempts: track.attempts + (wait > 0 ? 1 : 0), nextAt: Math.max(track.nextAt, wait > 0 ? nextAt : 0) })
      }
    })
    return 'stop'
  }

  /** The request was too large for something on the way: the same turns in smaller parts. */
  private async shrink(track: Track): Promise<Next> {
    return this.o.db.run('readwrite', async (tx) => {
      const now = await tx.get('tracks', track.id)
      if (!now) return 'next'
      if (now.deleting) return 'again'
      const partBytes = Math.floor(now.partBytes / 2)
      const turns = (await tx.of('parts', now.id)).flatMap((part) => part.turns)
      const parts = track.opened && turns.length > 0 && partBytes >= MIN_PART_BYTES ? repack(turns, partBytes) : null
      if (!parts) {
        tx.put('tracks', { ...now, stopped: true, problem: 'too_large' })
        return 'next'
      }
      tx.deleteOf('parts', now.id)
      parts.forEach((part, i) => tx.put('parts', { track: now.id, number: i + 1, turns: part }))
      tx.put('tracks', { ...now, partBytes, parts: parts.length, confirmed: 0 })
      return 'again'
    })
  }
}

const waitOf = (track: Track) => Math.min(FIRST_WAIT_MS * 2 ** track.attempts, LONGEST_WAIT_MS)
const unanswered = (answer: Answer) => answer.kind === 'network' || answer.kind === 'redirect'

function remove(tx: Tx, id: string): void {
  tx.delete('tracks', id)
  tx.deleteOf('parts', id)
}

async function finish(tx: Tx, track: Track): Promise<void> {
  tx.put('outcomes', { id: track.id, call: track.call, uuid: track.uuid, key: track.key, platform: track.platform, title: track.title, endedAt: track.endedAt, result: track.turns > 0 ? 'sent' : 'sent-without-captions' })
  const old = (await tx.all('outcomes')).sort((a, b) => b.endedAt - a.endedAt).slice(OUTCOMES)
  for (const outcome of old) tx.delete('outcomes', outcome.id)
}

/** The person asked to try again. Under an id the server closed with other content, it goes as a new track. */
export async function retryTrack(tx: Tx, id: string): Promise<void> {
  const track = await tx.get('tracks', id)
  if (!track) return
  const fresh = track.problem === 'closed' ? { uuid: crypto.randomUUID(), opened: false, confirmed: 0 } : {}
  // What the server holds under the old id is the same call: it goes, or it would be there twice.
  if (track.problem === 'closed') tx.put('tracks', { ...track, ...DELETION, id: crypto.randomUUID() })
  const size = track.problem === 'too_large' ? { partBytes: PART_BYTES } : {}
  tx.put('tracks', { ...track, ...fresh, ...size, stopped: false, attempts: 0, nextAt: 0, problem: null })
}

const DELETION = { deleting: true, stopped: false, attempts: 0, nextAt: 0, problem: null } as const

/** The last request was confirmed while the person was pressing delete: the choice still counts. */
async function justSent(tx: Tx, id: string): Promise<Track | null> {
  const sent = await tx.get('outcomes', id)
  if (!sent?.uuid) return null
  tx.delete('outcomes', id)
  return { ...sent, uuid: sent.uuid, startedAt: sent.endedAt, parts: 0, turns: 0, started: true, opened: true, confirmed: 0, partBytes: PART_BYTES, ...DELETION }
}

/**
 * The person deleted a track: gone here now, and at the server when something of it may be there, also when
 * that is not the connected one.
 */
export async function deleteTrack(tx: Tx, id: string): Promise<void> {
  const track = (await tx.get('tracks', id)) ?? (await justSent(tx, id))
  if (!track) return
  tx.deleteOf('parts', id)
  tx.put('tracks', { ...track, ...DELETION })
  if (!track.started) remove(tx, id)
}

/** The person gives up on the deletion at the server. */
export async function forgetTrack(tx: Tx, id: string): Promise<void> {
  if ((await tx.get('tracks', id))?.deleting) remove(tx, id)
}
