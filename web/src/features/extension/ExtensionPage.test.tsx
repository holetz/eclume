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

  /** The headings of the two parts, in page order. */
  const parts = () =>
    screen.getAllByRole('heading', { name: /carregue no Chrome|Instale no Chrome|Ligue à sua conta/ }).map((h) => h.textContent)

  it('opened by the desktop app, the first step is to connect, not to install', async () => {
    api()
    renderApp('/extensao?origem=app')
    await screen.findByRole('link', { name: 'Baixar a extensão' })

    expect(parts()).toEqual(['Ligue à sua conta', 'Só se o navegador ainda não tem: carregue no Chrome ou no Edge'])
    const skip = screen.getByRole('link', { name: 'Ainda não tenho: ver como carregar' })
    expect(skip).toHaveAttribute('href', '#extensao-instalar')
    expect(screen.getByText(/a cópia do app não volta: carregue à mão/)).toHaveTextContent(/feche o navegador/)
  })

  it('opened on the web, or by an app that sends no hint, asks before the steps', async () => {
    api()
    renderApp('/extensao?origem=outra')
    const skip = await screen.findByRole('link', { name: 'Já tenho: ir para a ligação' })

    expect(skip).toHaveAttribute('href', '#extensao-ligar')
    expect(screen.getByText(/a cópia do app não volta: carregue à mão/)).not.toHaveTextContent(/feche o navegador/)
    expect(parts()).toEqual(['Instale no Chrome ou no Edge', 'Ligue à sua conta'])
    expect(skip.compareDocumentPosition(screen.getByRole('link', { name: 'Baixar a extensão' }))).toBe(
      Node.DOCUMENT_POSITION_FOLLOWING,
    )
  })
})
