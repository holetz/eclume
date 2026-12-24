import type { Fetch } from '../src/core/api.ts'

export interface StoredTrack {
  platform: string
  title: string | null
  started_at: string
  ended_at: string | null
  state: 'open' | 'closed'
  parts: Map<number, { name: string; start_ms: number; end_ms: number; text: string }[]>
}
export interface Reply {
  status: number
  body?: unknown
  headers?: Record<string, string>
}
export interface Hit {
  method: string
  path: string
  token: string | null
  body: unknown
  /** The kind of call, for the tests that break one of them. */
  step: 'server' | 'pair' | 'me' | 'open' | 'part' | 'complete' | 'delete' | 'other'
}

const DAY = 24 * 3600 * 1000
const length = (value: unknown) => (typeof value === 'string' ? Array.from(value).length : -1)
const problem = (status: number, code: string): Reply => ({ status, body: { code, title: code } })

/** The meeting track rules of contract 2.41.0, as server/src/eclume_server/meeting_tracks.py applies them. */
export class FakeServer {
  contract = '2.41.0'
  bodyLimit = 1024 * 1024
  readonly accounts = new Map<string, { id: string; email: string; scopes: string[] }>()
  readonly codes = new Map<string, string>()
  readonly tracks = new Map<string, StoredTrack>()
  readonly hits: Hit[] = []
  /** Answers instead of the server, or breaks the connection. `lost`: the server acted, the answer never came. */
  fault: ((hit: Hit) => Reply | 'lost' | 'down' | null | undefined) | null = null

  account(token: string, id = 'a0000000-0000-4000-8000-000000000001', scopes = ['recordings:read', 'recordings:write']): string {
    this.accounts.set(token, { id, email: `${id.slice(0, 2)}@example.com`, scopes })
    return token
  }

  get closed(): StoredTrack[] {
    return [...this.tracks.values()].filter((t) => t.state === 'closed')
  }

  /** Everything the server holds of a track, in order. */
  static turns(track: StoredTrack) {
    return [...track.parts].sort(([a], [b]) => a - b).flatMap(([, turns]) => turns)
  }

  steps(): string[] {
    return this.hits.map((hit) => hit.step)
  }

  handle(method: string, path: string, token: string | null, raw: string): Reply | 'lost' | 'down' {
    let body: Record<string, unknown> = {}
    if (raw) body = JSON.parse(raw) as Record<string, unknown>
    const step: Hit['step'] =
      path === '/server' ? 'server' : path === '/devices/pair' ? 'pair' : path === '/me' ? 'me'
        : /\/parts\/\d+$/.test(path) ? 'part' : path.endsWith('/complete') ? 'complete' : method === 'DELETE' ? 'delete' : method === 'PUT' ? 'open' : 'other'
    const hit: Hit = { method, path, token, body, step }
    this.hits.push(hit)
    const fault = this.fault?.(hit)
    if (fault === 'down') return 'down'
    if (fault && fault !== 'lost') return fault
    const reply = this.answer(method, path, token, body, raw)
    return fault === 'lost' ? 'lost' : reply
  }

  private answer(method: string, path: string, token: string | null, body: Record<string, unknown>, raw: string): Reply {
    if (path === '/server') return { status: 200, body: { name: 'eclume', url: 'https://eclume.example.com', contract_version: this.contract } }
    if (path === '/devices/pair') {
      const secret = this.codes.get(String(body['code']).toUpperCase().replace('-', ''))
      if (!secret || !length(body['device_name']) || !['windows', 'macos', 'linux'].includes(String(body['platform']))) return problem(401, 'invalid_pairing_code')
      this.codes.clear()
      return { status: 201, body: { secret, token: {}, server: {} } }
    }
    const account = token === null ? undefined : this.accounts.get(token)
    if (!account) return problem(401, 'unauthorized')
    if (path === '/me') return { status: 200, body: { user: { id: account.id, email: account.email }, auth: { method: 'pat', scopes: account.scopes } } }
    const match = /^\/meeting-tracks\/([0-9a-f-]{36})(?:\/(parts\/(\d+)|complete))?$/.exec(path)
    if (!match) return problem(404, 'not_found')
    if (!account.scopes.includes('recordings:write')) return problem(403, 'insufficient_scope')
    if (new TextEncoder().encode(raw).length > this.bodyLimit) return problem(413, 'payload_too_large')
    // Postgres stores no NUL character in JSON or text.
    if (raw.includes('\\u0000')) return problem(500, 'internal_error')
    const id = match[1] as string
    const key = `${account.id}/${id}`
    const track = this.tracks.get(key)
    if (method === 'PUT' && !match[2]) return this.open(key, id, track, body)
    if (!track) return problem(404, 'not_found')
    if (method === 'DELETE') {
      this.tracks.delete(key)
      return { status: 204 }
    }
    if (match[3]) return this.part(id, track, Number(match[3]), body)
    if (match[2] === 'complete') return this.complete(id, track, body)
    return { status: 200, body: this.json(id, track) }
  }

  private open(key: string, id: string, track: StoredTrack | undefined, body: Record<string, unknown>): Reply {
    const { platform, title = null, started_at } = body as { platform: string; title: string | null; started_at: string }
    if (!['teams', 'meet'].includes(platform) || (title !== null && (length(title) < 0 || length(title) > 300)) || Number.isNaN(Date.parse(started_at))) return problem(422, 'validation_failed')
    if (!track) {
      const created: StoredTrack = { platform, title, started_at, ended_at: null, state: 'open', parts: new Map() }
      this.tracks.set(key, created)
      return { status: 201, body: this.json(id, created) }
    }
    if (track.platform !== platform || track.title !== title || track.started_at !== started_at) {
      if (track.state === 'closed') return problem(409, 'track_closed')
      Object.assign(track, { platform, title, started_at })
    }
    return { status: 200, body: this.json(id, track) }
  }

  private part(id: string, track: StoredTrack, number: number, body: Record<string, unknown>): Reply {
    const turns = body['turns'] as { name: string; start_ms: number; end_ms: number; text: string }[]
    const valid = number >= 1 && number <= 200 && Array.isArray(turns) && turns.length <= 1000 && turns.every((t) =>
      length(t.name) >= 1 && length(t.name) <= 200 && length(t.text) >= 0 && length(t.text) <= 2000 &&
      [t.start_ms, t.end_ms].every((ms) => Number.isInteger(ms) && ms >= 0 && ms <= DAY) && t.end_ms >= t.start_ms)
    if (!valid) return problem(422, 'validation_failed')
    if (JSON.stringify(track.parts.get(number)) === JSON.stringify(turns)) return { status: 200, body: this.json(id, track) }
    if (track.state === 'closed') return problem(409, 'track_closed')
    const others = [...track.parts].reduce((sum, [n, part]) => sum + (n === number ? 0 : part.length), 0)
    if (others + turns.length > 20_000) return problem(409, 'track_limit')
    track.parts.set(number, turns)
    return { status: 200, body: this.json(id, track) }
  }

  private complete(id: string, track: StoredTrack, body: Record<string, unknown>): Reply {
    const { ended_at, parts } = body as { ended_at: string; parts: number }
    if (track.state === 'closed') return track.ended_at === ended_at && track.parts.size === parts ? { status: 200, body: this.json(id, track) } : problem(409, 'track_closed')
    const span = Date.parse(ended_at) - Date.parse(track.started_at)
    if (!Number.isInteger(parts) || parts < 0 || parts > 200 || !(span >= 0 && span <= DAY)) return problem(422, 'validation_failed')
    const received = [...track.parts.keys()].sort((a, b) => a - b)
    if (received.length !== parts || received.some((n, i) => n !== i + 1)) return problem(409, 'parts_missing')
    Object.assign(track, { ended_at, state: 'closed' })
    return { status: 200, body: this.json(id, track) }
  }

  private json(id: string, track: StoredTrack) {
    return { ...track, id, parts: [...track.parts.keys()] }
  }

  /** The server as the `fetch` of the unit tests. `origins` are the addresses it answers at. */
  fetch(origins = ['https://eclume.example.com']): Fetch {
    return async (url, init) => {
      const { origin, pathname } = new URL(url)
      await Promise.resolve()
      if (init.signal?.aborted) throw new DOMException('aborted', 'AbortError')
      const headers = init.headers as Record<string, string>
      const reply = origins.includes(origin)
        ? this.handle(String(init.method), pathname.replace('/api/v1', ''), headers['Authorization']?.replace('Bearer ', '') ?? null, typeof init.body === 'string' ? init.body : '')
        : 'down'
      if (reply === 'lost' || reply === 'down') throw new TypeError('Failed to fetch')
      return new Response(reply.body === undefined ? null : JSON.stringify(reply.body), { status: reply.status, headers: reply.headers ?? {} })
    }
  }
}
