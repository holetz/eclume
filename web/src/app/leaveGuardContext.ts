import { createContext, useEffect, type ReactNode } from 'react'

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
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty])
}
