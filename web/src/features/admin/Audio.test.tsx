import { fireEvent, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { fixtures } from '../../test/fixtures'
import { mockFetch, problem } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'

beforeAll(() => preloadRoute('/admin/audio'))

afterEach(() => vi.unstubAllGlobals())

function mockAudioApi(extra: Parameters<typeof mockFetch>[0] = {}) {
  const settings = fixtures.adminSettings()
  return mockFetch({
    'GET /api/v1/admin/me': () => fixtures.adminMe(),
    'GET /api/v1/admin/settings': () => settings,
    'PATCH /api/v1/admin/settings': async (request) => ({
      ...settings,
      preprocessing: (await request.json()).preprocessing,
    }),
    ...extra,
  })
}

const sentBody = (http: ReturnType<typeof mockFetch>) => http.requests('PATCH /api/v1/admin/settings')[0].json()

describe('Audio preprocessing', () => {
  it('shows the seven steps in worker order, with 16 kHz mono always on', async () => {
    mockAudioApi()
    renderApp('/admin/audio')
    const list = await screen.findByRole('list', { name: 'Etapas do pré-processamento' })
    expect(screen.getByRole('heading', { level: 1, name: 'Pré-processamento de áudio' })).toBeInTheDocument()
    const items = within(list).getAllByRole('listitem')
    expect(items.map((item) => item.querySelector('strong')!.textContent)).toEqual([
      'Separar canais estéreo',
      'Cortar graves',
      'Redução de ruído',
      'Normalização de loudness',
      'Converter para 16 kHz mono',
      'Cortar silêncio',
      'Compactar silêncio',
    ])
    expect(items.map((item) => item.querySelector('.order-num')!.textContent)).toEqual(['01', '02', '03', '04', '05', '06', '07'])
    expect(within(items[4]).getByText('Sempre ligada')).toBeInTheDocument()
    expect(within(items[4]).queryByRole('switch')).not.toBeInTheDocument()
    expect(within(items[1]).getByText('Rumor e ruído de manuseio abaixo de 80 Hz')).toBeInTheDocument()
    expect(within(items[2]).getByText('RNNoise · força 0,6')).toBeInTheDocument()
    expect(within(items[3]).getByText('Alvo -16 LUFS')).toBeInTheDocument()
    expect(within(items[5]).getByText('Mais de 3 s no início e no fim')).toBeInTheDocument()
    expect(within(items[6]).getByText('Mais de 3 s no meio, reduzidos a 0,5 s de cada lado')).toBeInTheDocument()
    expect(screen.getByRole('switch', { name: 'Compactar silêncio' })).toBeChecked()
    expect(screen.getByRole('switch', { name: 'Separar canais estéreo' })).not.toBeChecked()
    expect(screen.getByRole('switch', { name: 'Cortar graves' })).toBeChecked()
    expect(screen.getByRole('switch', { name: 'Redução de ruído' })).toBeChecked()
    // The order is fixed: no drag handle.
    expect(document.querySelector('.grip')).toBeNull()
    expect(screen.getByRole('button', { name: 'Salvar' })).toBeDisabled()
  })

  it('adjusts the steps and saves only the whole preprocessing block', async () => {
    const http = mockAudioApi()
    renderApp('/admin/audio')
    await userEvent.click(await screen.findByRole('switch', { name: 'Separar canais estéreo' }))
    const denoise = screen.getByRole('button', { name: 'Ajustes de redução de ruído' })
    expect(denoise).toHaveAttribute('aria-expanded', 'false')
    await userEvent.click(denoise)
    expect(denoise).toHaveAttribute('aria-expanded', 'true')
    await userEvent.click(screen.getByRole('radio', { name: 'afftdn' }))
    fireEvent.change(screen.getByLabelText(/^Força/), { target: { value: '0.35' } })
    expect(screen.getByText('afftdn · força 0,35')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Ajustes de normalização de loudness' }))
    const target = screen.getByLabelText('Alvo (LUFS)')
    await userEvent.clear(target)
    await userEvent.type(target, '-18')
    await userEvent.click(screen.getByRole('button', { name: 'Ajustes de cortar graves' }))
    const cutoff = screen.getByLabelText('Frequência de corte (Hz)')
    await userEvent.clear(cutoff)
    await userEvent.type(cutoff, '100')
    await userEvent.click(screen.getByRole('button', { name: 'Ajustes de compactar silêncio' }))
    const keep = screen.getByLabelText('Mantido de cada lado (s)')
    await userEvent.clear(keep)
    await userEvent.type(keep, '1')
    expect(screen.getByText('Mais de 3 s no meio, reduzidos a 1 s de cada lado')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Salvar' }))
    expect(await screen.findByText('Configuração salva.')).toBeInTheDocument()

    const sent = await sentBody(http)
    expect(Object.keys(sent)).toEqual(['preprocessing'])
    expect(sent.preprocessing).toEqual({
      split_channels: { enabled: true },
      highpass: { enabled: true, frequency_hz: 100 },
      denoise: { enabled: true, method: 'afftdn', strength: 0.35 },
      loudnorm: { enabled: true, target_lufs: -18, true_peak_db: -1.5, lra: 11 },
      trim_silence: { enabled: true, min_silence_s: 3, threshold_db: -50 },
      compact_silence: { enabled: true, threshold_db: -40, min_silence_s: 3, keep_s: 1 },
    })
  })

  it('a value out of range marks the field and locks Salvar', async () => {
    mockAudioApi()
    renderApp('/admin/audio')
    await userEvent.click(await screen.findByRole('button', { name: 'Ajustes de cortar silêncio' }))
    const threshold = screen.getByLabelText('Limiar (dB)')
    await userEvent.clear(threshold)
    await userEvent.type(threshold, '-10')
    expect(threshold).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByText('Entre -80 e -20.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Salvar' })).toBeDisabled()
  })

  it('refuses a compaction window outside the contract', async () => {
    mockAudioApi()
    renderApp('/admin/audio')
    await userEvent.click(await screen.findByRole('button', { name: 'Ajustes de compactar silêncio' }))
    const minimum = screen.getByLabelText('Silêncio mínimo (s)')
    await userEvent.clear(minimum)
    await userEvent.type(minimum, '61')
    expect(minimum).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByText('Entre 1 e 60.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Salvar' })).toBeDisabled()
  })

  it('shows the server 422 on the field', async () => {
    mockAudioApi({
      'PATCH /api/v1/admin/settings': () =>
        problem('validation_failed', 422, {
          errors: [{ field: 'preprocessing.loudnorm.lra', message: 'fora da faixa aceita' }],
        }),
    })
    renderApp('/admin/audio')
    await userEvent.click(await screen.findByRole('switch', { name: 'Cortar silêncio' }))
    await userEvent.click(screen.getByRole('button', { name: 'Salvar' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('preprocessing.loudnorm.lra')
    await userEvent.click(screen.getByRole('button', { name: 'Ajustes de normalização de loudness' }))
    expect(screen.getByLabelText('Faixa de loudness (LRA)')).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByText('fora da faixa aceita')).toBeInTheDocument()
  })

  it('saves the audio retention ceiling only in the retention block', async () => {
    const http = mockAudioApi({
      'PATCH /api/v1/admin/settings': async (request) => ({
        ...fixtures.adminSettings(),
        retention: (await request.json()).retention,
      }),
    })
    renderApp('/admin/audio')
    const form = await screen.findByRole('form', { name: 'Retenção do áudio no servidor' })
    expect(within(form).getByRole('switch')).toBeChecked()
    expect(within(form).getByLabelText('Teto, em dias')).toHaveValue(90)
    expect(within(form).getByRole('button', { name: 'Aplicar o teto' })).toBeDisabled()

    const days = within(form).getByLabelText('Teto, em dias')
    await userEvent.clear(days)
    await userEvent.type(days, '120')
    await userEvent.click(within(form).getByRole('button', { name: 'Aplicar o teto' }))
    expect(await within(form).findByText('Teto salvo.')).toBeInTheDocument()
    expect(await sentBody(http)).toEqual({ retention: { audio_max_days: 120 } })
  })

  it('removes the ceiling with null and refuses an out-of-range value', async () => {
    const http = mockAudioApi({
      'PATCH /api/v1/admin/settings': async () => ({ ...fixtures.adminSettings(), retention: { audio_max_days: null } }),
    })
    renderApp('/admin/audio')
    const form = await screen.findByRole('form', { name: 'Retenção do áudio no servidor' })
    const days = within(form).getByLabelText('Teto, em dias')
    await userEvent.clear(days)
    await userEvent.type(days, '4000')
    expect(days).toHaveAttribute('aria-invalid', 'true')
    expect(within(form).getByRole('button', { name: 'Aplicar o teto' })).toBeDisabled()
    await userEvent.click(within(form).getByRole('switch'))
    await userEvent.click(within(form).getByRole('button', { name: 'Aplicar o teto' }))
    await within(form).findByText('Teto salvo.')
    expect(await sentBody(http)).toEqual({ retention: { audio_max_days: null } })
  })
})
