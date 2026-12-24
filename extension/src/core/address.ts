export type Address = { origin: string; code: string | null } | { error: 'address' | 'insecure' }

const LOCAL = new Set(['localhost', '127.0.0.1'])

/** What a person types or pastes: the server's address, or the pairing link its web page shows. */
export function parseAddress(input: string): Address {
  const text = input.trim()
  let url: URL
  try {
    url = new URL(/^[a-z][a-z0-9+.-]*:\/\//i.test(text) ? text : `https://${text}`)
  } catch {
    return { error: 'address' }
  }
  if (!url.hostname || url.username || url.password || /[*\s]/.test(url.hostname)) return { error: 'address' }
  if (url.protocol === 'http:' && !LOCAL.has(url.hostname)) return { error: 'insecure' }
  if (url.protocol !== 'https:' && url.protocol !== 'http:') return { error: 'address' }
  return { origin: url.origin, code: url.searchParams.get('codigo') }
}
