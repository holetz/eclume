// What belongs to one account does not cross over to another in the same tab: the user's data cache and
// the summary drafts kept in `sessionStorage` (`eclume-resumo-rascunho:<id>`). The admin panel has its
// own session and lives under `['admin']`, outside this cleanup.
import type { QueryClient, QueryKey } from '@tanstack/react-query'
import { endAccountEpoch } from '../api/client'
import { clearLateNotices } from './lateNotice'

const ACCOUNT_KEY = 'eclume-conta'
const DRAFT_PREFIX = 'eclume-resumo-rascunho:'

/**
 * Removes the user queries from the cache (everything outside `['admin']`), except the one in `keep`, and ends the
 * session epoch: a response still in flight is refused by the client (`StaleSessionError`).
 */
export function clearUserQueries(client: QueryClient, keep?: QueryKey): void {
  // What the requests in flight answer later belongs to the session that is ending here.
  endAccountEpoch()
  // What a save that failed late has to say was about the account that is ending.
  clearLateNotices()
  // A save that waits for the network (paused) would go out when it returns, as whoever the cookie is by then: the
  // mutation cache drops them with the rest of the account's data.
  client.getMutationCache().clear()
  const kept = keep && JSON.stringify(keep)
  client.removeQueries({
    predicate: (query) => query.queryKey[0] !== 'admin' && JSON.stringify(query.queryKey) !== kept,
  })
}

// An account change that happened while no shell was mounted (the sign-in form, the sign-up, the reset) is told to the
// shell that mounts next: it shows the notice once.
let switchNotice = false

/** Whether an account change is waiting to be told to the person; reading it clears it. */
export function takeSwitchNotice(): boolean {
  const pending = switchNotice
  switchNotice = false
  return pending
}

/** Clears what belonged to the previous account: the user cache (except `sessionKey`), the epoch and the tab's drafts. */
export function switchAccount(client: QueryClient, userId: string, sessionKey: QueryKey): void {
  clearUserQueries(client, sessionKey)
  try {
    const storage = window.sessionStorage
    const keys = Array.from({ length: storage.length }, (_, index) => storage.key(index))
    for (const key of keys) if (key?.startsWith(DRAFT_PREFIX)) storage.removeItem(key)
    storage.setItem(ACCOUNT_KEY, userId)
  } catch {
    // Best effort: the cache, which is what shows data on screen, has already been cleared.
  }
}

/**
 * On sign-in (login, signup or the cookie session): if the account is not the last one that used this
 * tab, clears the user cache (except the session just read, in `sessionKey`) and the tab's drafts, and
 * remembers the new account. The same account coming back finds its drafts again. Returns whether the
 * account changed.
 */
export function enterAccount(client: QueryClient, userId: string, sessionKey: QueryKey): boolean {
  let previous: string | null
  try {
    previous = window.sessionStorage.getItem(ACCOUNT_KEY)
    // The tab's first account: no other account's data to clear (the guard marks the account before
    // any draft is written).
    if (previous === null) window.sessionStorage.setItem(ACCOUNT_KEY, userId)
  } catch {
    // Without storage there is no saved draft and no way to know the previous account.
    return false
  }
  if (previous === null || previous === userId) return false
  switchAccount(client, userId, sessionKey)
  switchNotice = true
  return true
}
