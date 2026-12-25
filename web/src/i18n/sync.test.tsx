import { render, screen, waitFor } from '@testing-library/react'
import { useTranslation } from 'react-i18next'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { AppProviders } from '../app/providers'
import { createQueryClient } from '../app/queryClient'
import { useMe } from '../app/session'
import { fixtures } from '../test/fixtures'
import { mockFetch, problem } from '../test/http'
import { i18n } from './index'

/** A screen that reads the session, as the guarded routes and the login do. */
function SessionReader() {
  useMe()
  return null
}

/** One text of the `en` catalog on screen: it shows only once the app has loaded that catalog. */
function LibraryLabel() {
  const { t } = useTranslation('shell')
  return <p>{t('nav.item.library')}</p>
}

function renderSync(readsSession = true) {
  return render(
    <AppProviders client={createQueryClient({ retry: false })}>
      {readsSession && <SessionReader />}
      <LibraryLabel />
    </AppProviders>,
  )
}

function withBrowserLanguages(languages: string[]) {
  Object.defineProperty(navigator, 'languages', { configurable: true, get: () => languages })
}

// Only the module, never `loadLocale`: the first read of the file is not counted in a `waitFor`, and adding
// the catalog to i18n stays the app's job, which the first test asserts.
beforeAll(() => import('./en'))

afterEach(() => {
  withBrowserLanguages(['pt-BR'])
  vi.unstubAllGlobals()
})

describe('LocaleSync', () => {
  it('applies the account locale once /me answers', async () => {
    const me = fixtures.me()
    me.user.locale = 'en'
    mockFetch({ 'GET /api/v1/me': () => me })
    renderSync()
    await waitFor(() => expect(i18n.language).toBe('en'))
    // A literal, not read from `./en`: it also catches that catalog serving another language.
    expect(await screen.findByText('Library')).toBeInTheDocument()
    expect(document.documentElement.lang).toBe('en')
  })

  it('falls back to the browser language when the account never chose one', async () => {
    withBrowserLanguages(['en-GB', 'pt-BR'])
    const me = fixtures.me()
    me.user.locale = null
    mockFetch({ 'GET /api/v1/me': () => me })
    renderSync()
    await waitFor(() => expect(i18n.language).toBe('en'))
  })

  it('uses the browser language without a session', async () => {
    withBrowserLanguages(['fr-FR', 'en-US'])
    mockFetch({ 'GET /api/v1/me': () => problem('unauthorized', 401) })
    renderSync()
    await waitFor(() => expect(i18n.language).toBe('en'))
    expect(document.documentElement.lang).toBe('en')
  })

  it('never calls /me on its own', async () => {
    const calls = mockFetch({})
    renderSync(false)
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(calls.fetch).not.toHaveBeenCalled()
    expect(i18n.language).toBe('pt-BR')
  })
})
