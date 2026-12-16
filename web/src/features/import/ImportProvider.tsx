import { useEffect, type ReactNode } from 'react'
import { ImportContext } from './importContext'
import { preloadImportEngines, useImportQueue } from './useImportQueue'

/**
 * Mounts the import queue in the shell. While a file converts or uploads, leaving the page asks the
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

  useEffect(() => {
    if (!sending) return
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [sending])

  return <ImportContext.Provider value={queue}>{children}</ImportContext.Provider>
}
