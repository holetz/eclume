/** The answer to one request, reduced to what the sender decides on. */
export type Answer =
  | { kind: 'ok'; status: number; body: Record<string, unknown> }
  | { kind: 'error'; status: number; code: string; retryAfterMs: number | null }
  | { kind: 'redirect' }
  | { kind: 'network' }

export type Fetch = (url: string, init: RequestInit) => Promise<Response>

/** Below the 30 s after which the browser stops a worker that waits for an answer. */
const TIMEOUT_MS = 25_000

export interface Request {
  origin: string
  path: string
  method: 'GET' | 'PUT' | 'POST' | 'DELETE'
  token?: string
  body?: unknown
  signal?: AbortSignal
}

function record(value: unknown): Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : {}
}

/** `Retry-After` in seconds or as a date. */
function retryAfter(header: string | null, now: number): number | null {
  if (!header) return null
  const seconds = Number(header)
  if (Number.isFinite(seconds)) return Math.max(0, seconds * 1000)
  const date = Date.parse(header)
  return Number.isNaN(date) ? null : Math.max(0, date - now)
}

export async function call(fetcher: Fetch, request: Request, now: number): Promise<Answer> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (request.token) headers['Authorization'] = `Bearer ${request.token}`
  if (request.body !== undefined) headers['Content-Type'] = 'application/json'
  const timeout = AbortSignal.timeout(TIMEOUT_MS)
  try {
    const response = await fetcher(`${request.origin}/api/v1${request.path}`, {
      method: request.method,
      headers,
      body: request.body === undefined ? null : JSON.stringify(request.body),
      // Never followed: a redirect could carry the token or the captions to another address.
      redirect: 'manual',
      credentials: 'omit',
      cache: 'no-store',
      referrerPolicy: 'no-referrer',
      signal: request.signal ? AbortSignal.any([request.signal, timeout]) : timeout,
    })
    if (response.type === 'opaqueredirect' || (response.status >= 300 && response.status < 400)) return { kind: 'redirect' }
    const text = await response.text()
    let body: Record<string, unknown> = {}
    try {
      body = record(JSON.parse(text))
    } catch {
      // Not the API: a proxy's page, or no body at all.
    }
    if (response.ok) return { kind: 'ok', status: response.status, body }
    const code = typeof body['code'] === 'string' ? body['code'] : ''
    return { kind: 'error', status: response.status, code, retryAfterMs: retryAfter(response.headers.get('Retry-After'), now) }
  } catch {
    return { kind: 'network' }
  }
}
