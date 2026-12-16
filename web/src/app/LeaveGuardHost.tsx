import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { useBlocker } from 'react-router'
import { Dialog } from './Dialog'
import {
  LeaveGuardContext,
  leaves,
  useBeforeUnloadWarning,
  type LeaveEntry,
  type LeaveOptions,
} from './leaveGuardContext'

type Blocker = ReturnType<typeof useBlocker>

/** The leave dialog of a blocked navigation: keep editing resets, discard runs `onDiscard` and proceeds. */
export function LeaveDialog({ blocker, options, onDiscard }: { blocker: Blocker; options: LeaveOptions; onDiscard: () => void }) {
  const { t } = useTranslation('shell')
  return (
    <Dialog
      title={options.title}
      message={options.message}
      onClose={() => blocker.reset?.()}
      actions={
        <>
          <button type="button" className="btn btn-secondary" onClick={() => blocker.reset?.()}>
            {t('leave.keepEditing')}
          </button>
          <button
            type="button"
            className="btn btn-danger"
            onClick={() => {
              onDiscard()
              blocker.proceed?.()
            }}
          >
            {t('leave.discard')}
          </button>
        </>
      }
    />
  )
}

/** Without a host (an isolated component), the guard keeps its own blocker, as before. */
export function LocalLeaveGuard({ dirty, options }: { dirty: boolean; options: LeaveOptions }): ReactNode {
  useBeforeUnloadWarning(dirty)
  const blocker = useBlocker(({ currentLocation, nextLocation }) => leaves(dirty, currentLocation, nextLocation))
  if (blocker.state !== 'blocked') return null
  return <LeaveDialog blocker={blocker} options={options} onDiscard={() => options.onDiscard?.()} />
}

/**
 * The page's one leave blocker. React Router supports a single blocker at a time and consults only the last one
 * registered, so two guards on a page (the summary editor and a segment correction) cancelled each other: the
 * guards register here and this component blocks while any of them is dirty, asking once.
 */
export function LeaveGuardHost({ children }: { children: ReactNode }) {
  const { t } = useTranslation('shell')
  // The state holds what the render needs (who is dirty, and the text of the dialog at the moment it became dirty);
  // the ref always holds the latest entries for the blocker and the discard, which only run in handlers.
  const [dirtyEntries, setDirtyEntries] = useState<Map<string, LeaveEntry>>(new Map())
  const latest = useRef(new Map<string, LeaveEntry>())
  const set = useCallback((id: string, entry: LeaveEntry) => {
    latest.current.set(id, entry)
    setDirtyEntries((before) => {
      if (before.has(id) === entry.dirty) return before
      const next = new Map(before)
      if (entry.dirty) next.set(id, entry)
      else next.delete(id)
      return next
    })
  }, [])
  const remove = useCallback((id: string) => {
    latest.current.delete(id)
    setDirtyEntries((before) => {
      if (!before.has(id)) return before
      const next = new Map(before)
      next.delete(id)
      return next
    })
  }, [])
  const registry = useMemo(() => ({ set, remove }), [set, remove])

  const dirty = dirtyEntries.size > 0
  useBeforeUnloadWarning(dirty)
  const blocker = useBlocker(({ currentLocation, nextLocation }) =>
    leaves([...latest.current.values()].some((entry) => entry.dirty), currentLocation, nextLocation),
  )

  // A save in flight that lands while the dialog is open leaves nothing to lose: the person chose to leave.
  const proceed = blocker.state === 'blocked' && !dirty ? blocker.proceed : undefined
  useEffect(() => {
    proceed?.()
  }, [proceed])

  const first = dirtyEntries.values().next().value
  // The discard runs for every dirty entry, so with more than one the dialog says so instead of naming only the first.
  const options: LeaveOptions | undefined =
    dirtyEntries.size > 1 ? { title: t('leave.manyTitle'), message: t('leave.manyMessage') } : first?.options
  return (
    <LeaveGuardContext.Provider value={registry}>
      {children}
      {blocker.state === 'blocked' && options && (
        <LeaveDialog
          blocker={blocker}
          options={options}
          onDiscard={() => {
            for (const entry of latest.current.values()) if (entry.dirty) entry.options.onDiscard?.()
          }}
        />
      )}
    </LeaveGuardContext.Provider>
  )
}
