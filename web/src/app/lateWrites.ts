// A save or a delete answers after the screen that asked for it may be gone: the person went to another record, back
// to the same one, or out of the area. What the answer does is decided by the page on show when it ends, never by the
// page that asked, and never after the session it belonged to has ended (#746).
import { useCallback, useEffect, useRef } from 'react'
import { currentAccountEpoch, StaleSessionError } from '../api/client'
import { i18n } from '../i18n'
import { postLateNotice } from './lateNotice'

/**
 * Whether a record's own page is on show. Called by the page, which stays mounted from one record to the next on its
 * route, and answers false once the page is left altogether. The answer is read when the request ends.
 */
export function useShownRecord(id: string): (record: string) => boolean {
  const shown = useRef<string | null>(null)
  useEffect(() => {
    shown.current = id
    return () => {
      shown.current = null
    }
  }, [id])
  return useCallback((record) => shown.current === record, [])
}

/** The session epoch when the request started: the context a late answer is compared with. */
export const startedInEpoch = () => currentAccountEpoch()

/** Spread into the options of a mutation: its callbacks receive the session it started in as their context. */
export const inSession = { onMutate: startedInEpoch }

/** Whether the session the request belonged to is still the one in use. */
export const sameSession = (epoch: number | undefined) => epoch === currentAccountEpoch()

/**
 * Spread into the options of a save whose form can be gone when it fails: the form shows the error while it is on
 * screen; once it is gone, the shell tells it, naming what was not saved. A failure after the session ended, or the
 * client's own refusal of such an answer, says nothing.
 */
export function useLateFailure(name: string | (() => string)) {
  const alive = useRef(true)
  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
    }
  }, [])
  return {
    ...inSession,
    onError: (error: unknown, _variables: unknown, epoch: number | undefined) => {
      if (alive.current || !sameSession(epoch) || error instanceof StaleSessionError) return
      postLateNotice(i18n.t('shell:late.notSaved', { name: typeof name === 'function' ? name() : name }))
    },
  }
}
