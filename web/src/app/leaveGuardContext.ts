// The leave guard is split in three files because the react-refresh lint rule forbids a component and a hook in one:
// this one holds the context and the helpers, `LeaveGuardHost.tsx` the host and dialog components, `useLeaveGuard.tsx`
// the hook.
import { createContext, useEffect, type ReactNode } from 'react'
import { guardChunkReload } from './chunkReload'

export interface LeaveOptions {
  title: string
  message: ReactNode
  /** Runs when the person confirms leaving, before navigating (e.g.: deleting the saved draft). */
  onDiscard?: () => void
}

export interface LeaveEntry {
  dirty: boolean
  options: LeaveOptions
}

/** What a `useLeaveGuard` call tells the page's `LeaveGuardHost`. */
export interface LeaveRegistry {
  set: (id: string, entry: LeaveEntry) => void
  remove: (id: string) => void
}

export const LeaveGuardContext = createContext<LeaveRegistry | null>(null)

/** Leaving to another app route (the `pathname` changes) with something dirty; the search and the `#` go through. */
export function leaves(dirty: boolean, current: { pathname: string }, next: { pathname: string }) {
  return dirty && current.pathname !== next.pathname
}

/** The browser's own warning on closing or reloading the tab, while something is dirty. */
export function useBeforeUnloadWarning(dirty: boolean) {
  useEffect(() => {
    if (!dirty) return
    const warn = (event: BeforeUnloadEvent) => event.preventDefault()
    window.addEventListener('beforeunload', warn)
    // The same decision for a failed chunk: the page is not reloaded over unsaved text.
    const unguard = guardChunkReload(() => true)
    return () => {
      window.removeEventListener('beforeunload', warn)
      unguard()
    }
  }, [dirty])
}
