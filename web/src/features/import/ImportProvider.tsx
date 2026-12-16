import { useEffect, type ReactNode } from 'react'
import { ImportContext } from './importContext'
import { hasUnsent, preloadImportEngines, useImportQueue } from './useImportQueue'

/**
 * Mounts the import queue in the shell. While files are waiting, converting or uploading, leaving the page asks the
 * browser for confirmation.
 */
export function ImportProvider({ children }: { children: ReactNode }) {
  const queue = useImportQueue()
  const { sending } = queue

  // Brings the conversion and upload code in once the shell is idle, while the connection is up.
  useEffect(() => {
    const idle = window.requestIdleCallback
    if (!idle) {
      const timer = window.setTimeout(preloadImportEngines, 2000)
      return () => window.clearTimeout(timer)
    }
    const handle = idle(preloadImportEngines, { timeout: 5000 })
    return () => window.cancelIdleCallback(handle)
  }, [])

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
