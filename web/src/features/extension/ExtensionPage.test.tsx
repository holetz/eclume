import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { fixtures } from '../../test/fixtures'
import { mockFetch, problem } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'

beforeAll(() => preloadRoute('/extensao'))

afterEach(() => vi.unstubAllGlobals())

const CODES = 'POST /api/v1/devices/pairing-codes'

function api(extra: Parameters<typeof mockFetch>[0] = {}) {
  return mockFetch({
    'GET /api/v1/me': () => fixtures.me(),
    'GET /api/v1/tokens': () => ({ items: [], next_cursor: null }),
    'GET /api/v1/agenda-types': () => fixtures.agendaTypePage(),
    ...extra,
  })
}

describe('the browser extension page', () => {
  it('offers the package and the steps with nothing connected', async () => {
    const http = api()
    renderApp('/extensao')
    const download = await screen.findByRole('link', { name: 'Baixar a extensão' })

    expect(download).toHaveAttribute('href', '/packages/eclume-extension.zip')
    expect(download).toHaveAttribute('download')
    expect(await screen.findByText('Nenhum computador ou navegador vinculado.')).toBeInTheDocument()
    expect(screen.getByText(window.location.origin)).toBeInTheDocument()
    // A new code voids the previous one, so none is made until asked.
    expect(http.requests(CODES)).toHaveLength(0)
  })

  it('makes a code when asked', async () => {
    api({
      [CODES]: () => ({ ...fixtures.pairingCodeCreated(), expires_at: new Date(Date.now() + 600_000).toISOString() }),
      'GET /api/v1/devices/pairing-codes/:id': () => fixtures.pairingCodeCreated(),
    })
    renderApp('/extensao')
    await userEvent.click(await screen.findByRole('button', { name: 'Gerar código de vínculo' }))

    expect(await screen.findByText(fixtures.pairingCodeCreated().display!)).toBeInTheDocument()
  })

  it('a code that could not be made says so', async () => {
    api({ [CODES]: () => problem('internal_error', 500) })
    renderApp('/extensao')
    await userEvent.click(await screen.findByRole('button', { name: 'Gerar código de vínculo' }))

    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(within(screen.getByRole('main')).getByRole('button', { name: 'Gerar código de vínculo' })).toBeEnabled()
  })
})
