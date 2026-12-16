import { useTranslation } from 'react-i18next'
import { useEffect } from 'react'
import { useRouteError } from 'react-router'
import { isChunkError } from './chunkReload'
import { PageHead } from './PageHead'
import { PageStatus } from './RequireSession'
import { usePageTitle } from './usePageTitle'

function useErrorCopy() {
  const { t } = useTranslation('shell')
  const error = useRouteError()
  useEffect(() => console.error(error), [error])
  return isChunkError(error)
    ? { title: t('routeError.updatedTitle'), text: t('routeError.updatedText') }
    : { title: t('routeError.failedTitle'), text: t('routeError.failedText') }
}

export function ReloadButton() {
  const { t } = useTranslation('shell')
  return (
    <button type="button" className="btn btn-primary" onClick={() => window.location.reload()}>
      {t('routeError.reload')}
    </button>
  )
}

/** Error of an authenticated page: shows in the shell's `Outlet`, which stays up. */
export function RouteError() {
  const { title, text } = useErrorCopy()
  return (
    <section>
      <PageHead title={title} />
      <p className="text-muted">{text}</p>
      <ReloadButton />
    </section>
  )
}

/** Error outside the shell (login, signup, pair, admin): full page, without the root unmounting. */
export function RootError() {
  const { title, text } = useErrorCopy()
  usePageTitle(title)
  return (
    <main>
      <PageStatus>
        <h1>{title}</h1>
        <p>{text}</p>
        <ReloadButton />
      </PageStatus>
    </main>
  )
}
