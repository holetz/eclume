import { useEffect, type ReactNode } from 'react'
import { ImportContext } from './importContext'
import { hasUnsent, useImportQueue } from './useImportQueue'

/**
 * Mounts the import queue in the shell. While files are waiting, converting or uploading, leaving the page asks the
 * browser for confirmation.
 */
export function ImportProvider({ children }: { children: ReactNode }) {
  const queue = useImportQueue()
  const { sending } = queue

  // Leaving or reloading drops the files not sent yet, not only the one being sent; finished and canceled ones are
  // no reason to ask.
  const unsent = hasUnsent(queue.items)
  const warn = sending || unsent
  useEffect(() => {
    if (!warn) return
    const ask = (event: BeforeUnloadEvent) => {
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', ask)
    return () => window.removeEventListener('beforeunload', ask)
  }, [warn])

  return <ImportContext.Provider value={queue}>{children}</ImportContext.Provider>
}
