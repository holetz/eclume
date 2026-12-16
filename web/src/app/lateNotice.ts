// The notice of a save that failed after the form that made it was gone: there is no form left to carry the error, so
// the shell tells it from wherever the person is. The user's own data, so an account change clears it (#746).
import { useSyncExternalStore } from 'react'

export interface LateNotice {
  id: number
  message: string
}

let notices: readonly LateNotice[] = []
let nextId = 1
const listeners = new Set<() => void>()

function publish(next: readonly LateNotice[]) {
  notices = next
  for (const listener of listeners) listener()
}

/** Tells the person something that no longer has a screen of its own to say it. */
export function postLateNotice(message: string): void {
  publish([...notices, { id: nextId++, message }])
}

export function dismissLateNotice(id: number): void {
  publish(notices.filter((notice) => notice.id !== id))
}

export function clearLateNotices(): void {
  if (notices.length > 0) publish([])
}

export function useLateNotices(): readonly LateNotice[] {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    () => notices,
  )
}
