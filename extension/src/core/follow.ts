import type { Call } from './model.ts'

// What the desktop app of this computer is told about the calls, so its recording ends with the call and not
// when the browser lets go of the microphone. Never the title, a name or a caption.
// docs/standards/code/browser-extension.md §The desktop app.

export interface News {
  /**
   * `gone`: the controls left the page and nothing says why. The call may go on in another window, as in the
   * compact view of a site, so it is not an end. `back`: the same call is on the page again.
   */
  type: 'started' | 'gone' | 'back' | 'ended'
  call: string
  site: string
  at: number
}

/** A call the app knows about. */
export interface Followed {
  /** The id the app has. */
  id: string
  /** The row of `calls`: another one when the same call came back to the page. */
  call: string
  site: string
  tabId: number
  title: string | null
  gone: boolean
}

/** How long a call that may be the one that went away waits for its title. */
const TITLE_MS = 12_000

/**
 * Compares the calls being followed with the ones there are. `unsure` is the call whose controls just left the
 * page with no other sign of its end.
 */
export function follow(followed: Followed[], calls: Call[], unsure: string | null, tabs: Set<number>, now: number): { followed: Followed[]; news: News[] } {
  const news: News[] = []
  const tell = (type: News['type'], { id, site }: { id: string; site: string }) => news.push({ type, call: id, site, at: now })
  let kept: Followed[] = []
  for (const old of followed) {
    const row = calls.find((call) => call.id === old.call)
    if (row) kept.push({ ...old, title: row.title ?? old.title })
    else if (!old.gone && old.call === unsure) {
      tell('gone', old)
      kept.push({ ...old, gone: true })
    } else if (old.gone && tabs.has(old.tabId)) kept.push(old)
    else tell('ended', old)
  }
  for (const row of calls) {
    if (kept.some((one) => one.call === row.id)) continue
    const before = kept.find((one) => one.gone && one.tabId === row.tabId)
    if (before) {
      if (row.title === null && row.capturing && now - row.startedAt < TITLE_MS) continue
      kept = kept.filter((one) => one !== before)
      if (row.title !== null && row.title === before.title) {
        tell('back', before)
        kept.push({ ...before, call: row.id, gone: false })
        continue
      }
    }
    tell('started', row)
    kept.push({ id: row.id, call: row.id, site: row.site, tabId: row.tabId, title: row.title, gone: false })
  }
  return { followed: kept, news }
}
