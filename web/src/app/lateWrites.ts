// A save or a delete answers after the screen that asked for it may be gone: the person went to another record, back
// to the same one, or out of the area. What the answer does is decided by the page on show when it ends, never by the
// page that asked, and never after the session it belonged to has ended (#746).
import { useEffect, useRef, type RefObject } from 'react'
import { currentAccountEpoch, StaleSessionError } from '../api/client'
import { i18n } from '../i18n'
import { postLateNotice } from './lateNotice'

let routeOnShow: string | null = null

/**
 * Called by the shell: keeps the path on show, for a request that ends after the page that asked is gone (left, left
 * and come back, left for good). Null once the shell itself is gone.
 */
export function useRouteOnShow(pathname: string): void {
  useEffect(() => {
    routeOnShow = pathname
    return () => {
      routeOnShow = null
    }
  }, [pathname])
}

/** Whether `path` is the route on show now: the page that asked decides with this, never by its own instance. */
export const isOnShow = (path: string): boolean => routeOnShow === path

/** The session epoch when the request started: the context a late answer is compared with. */
export const startedInEpoch = () => currentAccountEpoch()

/** Spread into the options of a mutation: its callbacks receive the session it started in as their context. */
export const inSession = { onMutate: startedInEpoch }

/** The same, keeping also the route the request started in, to be compared later with the one on show. */
export const inSessionAt = (path: string) => ({ onMutate: () => ({ epoch: startedInEpoch(), path }) })

/** Whether the session the request belonged to is still the one in use. */
export const sameSession = (epoch: number | undefined) => epoch === currentAccountEpoch()

/**
 * Spread into the options of a save whose form can be gone when it fails: the form shows the error while it is on
 * screen; once it is gone, the shell tells it, naming what was not saved. A failure after the session ended, or the
 * client's own refusal of such an answer, says nothing.
 */
export function useLateFailure(name: string | (() => string), opening?: RefObject<number>) {
  const alive = useRef(true)
  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
    }
  }, [])
  return {
    // `opening` counts the times a form that outlives its saves (a field's) was closed: a save made in an earlier
    // opening has no form left to show its error.
    onMutate: () => ({ epoch: startedInEpoch(), opening: opening?.current }),
    onError: (error: unknown, _variables: unknown, started: { epoch: number; opening: number | undefined } | undefined) => {
      const formOpen = alive.current && started?.opening === opening?.current
      if (formOpen || !sameSession(started?.epoch) || error instanceof StaleSessionError) return
      postLateNotice(i18n.t('shell:late.notSaved', { name: typeof name === 'function' ? name() : name }))
    },
  }
}
