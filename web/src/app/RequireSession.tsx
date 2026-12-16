import { useTranslation } from 'react-i18next'
import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Navigate, useLocation } from 'react-router'
import { onAccountMismatch, setPageAccount } from '../api/client'
import { errorMessage } from '../api/problem'
import { NoticePage } from '../features/auth/NoticePage'
import { enterAccount, switchAccount, takeSwitchNotice } from './accountScope'
import { AppShell } from './AppShell'
import styles from './RequireSession.module.css'
import { ME_KEY, useLogout, useMe } from './session'
import { LeaveGuardHost } from './LeaveGuardHost'

/** The `Suspense` fallback of an on-demand page. */
export function PageLoading() {
  const { t } = useTranslation()
  return <p role="status">{t('loading')}</p>
}

export function PageStatus({ children }: { children: ReactNode }) {
  return (
    <div className={styles.status} role="status">
      {children}
    </div>
  )
}

/**
 * Guard of the authenticated routes: without a session, leads to the login with the return route; with the notice in
 * force not yet accepted, asks for acceptance before the shell.
 */
export function RequireSession() {
  const { t } = useTranslation(['common', 'shell'])
  const me = useMe()
  const location = useLocation()
  const logout = useLogout()
  const queryClient = useQueryClient()
  const userId = me.data?.user.id
  // The account the mounted shell serves. A different one in `/me` (another tab signed in, a reconnect) unmounts the shell
  // in the same commit that sees it: the old account's typed text and unsent imports go with it (the queue aborts its
  // uploads, a save in flight loses its screen), and only after the cache, the epoch and the drafts are cleared does the
  // shell mount again, for the new account. The same account's `/me` renewing changes nothing here.
  const [scoped, setScoped] = useState<string | null>(null)
  const [switched, setSwitched] = useState(false)
  const last = useRef<string | null>(null)

  // The server refused a request for another account than this page's: the session is now that other account's, so
  // `/me` is read again and the change above runs. The refused request is not sent again.
  useEffect(
    () => onAccountMismatch(() => void queryClient.refetchQueries({ queryKey: ME_KEY }, { cancelRefetch: false })),
    [queryClient],
  )

  // The session that already came from the cookie (without going through login) also marks the tab's account.
  useEffect(() => {
    if (!userId) return
    // From here on, every request says which account this page is for.
    setPageAccount(userId)
    // Seen from memory, so it does not depend on `sessionStorage`.
    const changed =
      last.current !== null && last.current !== userId
        ? (switchAccount(queryClient, userId, ME_KEY), true)
        : enterAccount(queryClient, userId, ME_KEY)
    // A change made on the sign-in, sign-up or reset page, before this shell existed, is told here too.
    const told = takeSwitchNotice() || changed
    last.current = userId
    // The shell mounts again for this account only after the clear above has run.
    queueMicrotask(() => {
      if (told) setSwitched(true)
      setScoped(userId)
    })
  }, [queryClient, userId])

  if (me.isPending) return <PageStatus>{t('loading')}</PageStatus>
  // A refetch that fails with the session already loaded does not bring the shell down: React Query keeps the
  // data, and the failure becomes the connection banner. The error screen only shows with no session at all in cache.
  if (me.isError && !me.data) {
    return (
      <PageStatus>
        <p>{errorMessage(me.error)}</p>
        <button type="button" className="btn btn-secondary" onClick={() => me.refetch()}>
          {t('retry')}
        </button>
      </PageStatus>
    )
  }
  if (!me.data) {
    const volta = encodeURIComponent(location.pathname + location.search)
    return <Navigate to={`/entrar?volta=${volta}`} replace />
  }
  if (me.data.notice_required) {
    return <NoticePage onLogout={() => logout.mutate()} loggingOut={logout.isPending} />
  }
  // Another account is being cleared: nothing of the shell shows meanwhile.
  if (scoped !== userId) return <PageStatus>{t('loading')}</PageStatus>
  const { user } = me.data
  return (
    <>
      {switched && (
        <p className={styles.switched} role="status" aria-label={t('shell:accountChanged.label')}>
          <span>{t('shell:accountChanged.text')}</span>
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => setSwitched(false)}>
            {t('close')}
          </button>
        </p>
      )}
      <LeaveGuardHost key={scoped}>
        <AppShell
          user={{ name: user.name, email: user.email }}
          onLogout={() => logout.mutate()}
          loggingOut={logout.isPending}
        />
      </LeaveGuardHost>
    </>
  )
}
