// Firefox only: scripts/build.ts injects this into the Firefox bundles that ask for permissions. A match
// pattern of Firefox takes no port, so `https://host:8443/*` is refused and no server on a port would connect.
import { Database } from '../core/db.ts'

export const withoutPort = (pattern: string) => pattern.replace(/^([^:]+:\/\/[^/]*?):\d+\//, '$1/')

type Permissions = Pick<typeof chrome.permissions, 'contains' | 'request' | 'remove'>
type Origins = chrome.permissions.Permissions

/** `current` is the server connected now: its permission is kept when another port of its host is given back. */
export function adapt(permissions: Permissions, current: () => Promise<string | undefined>): void {
  const contains = permissions.contains.bind(permissions)
  const request = permissions.request.bind(permissions)
  const remove = permissions.remove.bind(permissions)
  const portless = (asked: Origins): Origins => (asked.origins ? { ...asked, origins: asked.origins.map(withoutPort) } : asked)
  permissions.contains = ((asked: Origins) => contains(portless(asked))) as Permissions['contains']
  // Nothing awaited before it: the browser only asks during the click.
  permissions.request = ((asked: Origins) => request(portless(asked))) as Permissions['request']
  permissions.remove = (async (asked: Origins) => {
    const used = await current()
    const kept = used === undefined ? undefined : withoutPort(`${used}/*`)
    const origins = portless(asked).origins?.filter((origin) => origin !== kept)
    return origins?.length === 0 ? true : remove({ ...asked, ...(origins && { origins }) })
  }) as Permissions['remove']
}

if (globalThis.chrome?.permissions) {
  const db = new Database()
  adapt(chrome.permissions, () => db.run('readonly', async (tx) => (await tx.setting('connection'))?.origin))
}
