import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { loadLocale, setLocale } from '../../i18n'
import { fixtures } from '../../test/fixtures'
import { empty, json, mockFetch } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'

beforeAll(() => Promise.all([preloadRoute('/app-movel', '/parear'), loadLocale('en')]))

const SERVER_DATE = 'Sun, 27 Sep 2026 14:02:18 GMT'

// Only the date and `performance.now()` (the countdown anchor) are fake, at the fixture's server
// instant: the expiry does not depend on the real clock. The timers stay real, for React Query
// and Testing Library.
beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date', 'performance'] })
  vi.setSystemTime(new Date(SERVER_DATE))
})

afterEach(async () => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  await setLocale('pt-BR')
})

function devicePage() {
  const page = fixtures.tokenPage()
  const [desktop] = page.items
  page.items = [
    desktop,
    {
      ...desktop,
      id: '01928f3a-1c00-7a00-8000-000000000705',
      name: 'Pixel 8 · Mariana',
      platform: 'android',
      created_at: '2026-09-12T10:20:00Z',
      last_used_at: null,
    },
  ]
  return page
}

function mockMobileApi(extra: Parameters<typeof mockFetch>[0] = {}) {
  return mockFetch({
    'GET /api/v1/me': () => fixtures.me(),
    'POST /api/v1/devices/pairing-codes': () => json(fixtures.pairingCodeCreated(), 201, { Date: SERVER_DATE }),
    'GET /api/v1/devices/pairing-codes/:id': () => ({ ...fixtures.pairingCodeUsed(), status: 'pending', token_id: null }),
    'GET /api/v1/tokens': () => devicePage(),
    ...extra,
  })
}

describe('mobile app', () => {
  it('reads in English, device dates included, when the account chose English', async () => {
    const me = fixtures.me()
    mockMobileApi({ 'GET /api/v1/me': () => ({ ...me, user: { ...me.user, locale: 'en' } }) })
    renderApp('/app-movel')
    expect(await screen.findByRole('heading', { name: 'Mobile app' })).toBeInTheDocument()
    expect(await screen.findByRole('img', { name: 'QR code to pair the phone' })).toBeInTheDocument()
    expect(screen.getByText(/Valid for 9:42/)).toBeInTheDocument()
    const phones = screen.getByRole('region', { name: 'Linked phones' })
    expect(within(phones).getByText(/Paired on 09\/12 · not synced yet/)).toBeInTheDocument()
    expect(within(phones).getByRole('button', { name: 'Unpair Pixel 8 · Mariana' })).toBeInTheDocument()
  })

  it('generates the code on opening and shows the QR, the steps, the expiry and the text code', async () => {
    const http = mockMobileApi()
    renderApp('/app-movel')
    expect(await screen.findByRole('heading', { name: 'App móvel' })).toBeInTheDocument()
    const qr = await screen.findByRole('img', { name: 'Código QR para parear o celular' })
    expect(qr.querySelectorAll('path').length).toBeGreaterThan(10)
    expect(qr.querySelector('path')).toHaveAttribute('fill', '#000')
    expect(screen.getByText('Toque em Ler um código')).toBeInTheDocument()
    expect(screen.getByText(/Válido por 9:42/)).toBeInTheDocument()
    expect(screen.getByText('K7Q-4MX')).toBeInTheDocument()
    expect(http.requests('POST /api/v1/devices/pairing-codes').length).toBeGreaterThanOrEqual(1)
  })

  it('lists only the paired phones and unpairs after confirming', async () => {
    const http = mockMobileApi({ 'DELETE /api/v1/tokens/:id': () => empty(204) })
    renderApp('/app-movel')
    const list = await screen.findByRole('region', { name: 'Celulares vinculados' })
    expect(await within(list).findByText('Pixel 8 · Mariana')).toBeInTheDocument()
    expect(within(list).getByText(/Pareado em 12\/09 · ainda sem sincronização/)).toBeInTheDocument()
    expect(within(list).queryByText('Desktop — notebook da Mariana')).not.toBeInTheDocument()
    const tokens = http.requests('GET /api/v1/tokens')
    expect(new URL(tokens[0].url).searchParams.get('kind')).toBe('device')

    await userEvent.click(within(list).getByRole('button', { name: 'Desvincular Pixel 8 · Mariana' }))
    const dialog = screen.getByRole('dialog', { name: 'Desvincular Pixel 8 · Mariana?' })
    expect(within(dialog).getByText('O celular para de sincronizar até entrar de novo.')).toBeInTheDocument()
    await userEvent.click(within(dialog).getByRole('button', { name: 'Desvincular' }))
    await vi.waitFor(() => expect(http.requests('DELETE /api/v1/tokens/:id')).toHaveLength(1))
    expect(new URL(http.requests('DELETE /api/v1/tokens/:id')[0].url).pathname).toBe(
      '/api/v1/tokens/01928f3a-1c00-7a00-8000-000000000705',
    )
  })

  it('with no phones, says none is paired', async () => {
    mockMobileApi({ 'GET /api/v1/tokens': () => ({ items: [], next_cursor: null }) })
    renderApp('/app-movel')
    expect(await screen.findByText('Nenhum celular vinculado ainda.')).toBeInTheDocument()
  })
})

describe('pairing page', () => {
  it('is public, shows the formatted code and does not call the API', async () => {
    const http = mockFetch({})
    renderApp('/parear?codigo=K7Q4MX&ca=3f9a')
    expect(await screen.findByRole('heading', { name: 'Parear o celular' })).toBeInTheDocument()
    expect(screen.getByText('K7Q-4MX')).toBeInTheDocument()
    expect(screen.getByText(/Abra o app no celular e toque em Ler um código/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Entrar no eclume' })).toHaveAttribute('href', '/entrar')
    expect(http.calls).toHaveLength(0)
  })
})
