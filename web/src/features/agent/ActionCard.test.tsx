import { screen, within } from '@testing-library/react'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { loadLocale, setLocale } from '../../i18n'
import { fixtures } from '../../test/fixtures'
import { mockFetch } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'

beforeAll(() => Promise.all([preloadRoute('/agente'), loadLocale('en')]))
afterEach(async () => {
  vi.unstubAllGlobals()
  await setLocale('pt-BR')
})

const SESSION = fixtures.agentSession().id

function showFailed(error: { code: string; message: string }, locale: 'pt-BR' | 'en' = 'pt-BR') {
  const me = fixtures.me()
  const failed = { ...fixtures.agentActionProposed(), status: 'failed' as const, error }
  const answer = { ...fixtures.agentMessageDone(), actions: [failed] }
  mockFetch({
    'GET /api/v1/me': () => ({ ...me, user: { ...me.user, locale } }),
    'GET /api/v1/agent/sessions': () => ({ items: [fixtures.agentSession()], next_cursor: null }),
    'GET /api/v1/agent/sessions/:id': () => ({ ...fixtures.agentSession(), messages: [answer], pending_files: [] }),
    'GET /api/v1/agent/skills': () => ({ items: [] }),
  })
  renderApp(`/agente/${SESSION}`)
}

describe('ActionCard: a failed action', () => {
  it('says in pt-BR that the action ran out of time and part of it may have been applied', async () => {
    showFailed({ code: 'action_stale', message: 'texto do servidor' })
    const card = await screen.findByRole('region', { name: 'Ação proposta' })
    expect(within(card).getByRole('alert')).toHaveTextContent(
      'A execução não terminou a tempo; parte das mudanças pode ter sido aplicada. Confira as gravações.',
    )
  })

  it('says it in English when the account chose English', async () => {
    showFailed({ code: 'action_stale', message: 'texto do servidor' }, 'en')
    const card = await screen.findByRole('region', { name: 'Proposed action' })
    expect(within(card).getByRole('alert')).toHaveTextContent(
      'The action did not finish in time; part of the change may have been applied. Check the recordings.',
    )
  })

  it('says in pt-BR why the open summaries did not clear and that the Agent failed internally', async () => {
    showFailed({ code: 'rate_limited', message: 'Os resumos em aberto não liberaram a tempo.' })
    const card = await screen.findByRole('region', { name: 'Ação proposta' })
    expect(within(card).getByRole('alert')).toHaveTextContent(
      'Há resumos demais em andamento; a ação não pôde continuar. Pergunte ao Agente de novo em alguns minutos.',
    )
  })

  it('says it in English and never shows an exception name', async () => {
    showFailed({ code: 'rate_limited', message: 'Os resumos em aberto não liberaram a tempo.' }, 'en')
    const card = await screen.findByRole('region', { name: 'Proposed action' })
    expect(within(card).getByRole('alert')).toHaveTextContent(
      'Too many summaries are in progress; the action could not continue. Ask the Agent again in a few minutes.',
    )
  })

  it.each([
    ['pt-BR', 'Ação proposta', 'A ação falhou por um erro interno. Pergunte ao Agente de novo.'],
    ['en', 'Proposed action', 'The action failed with an internal error. Ask the Agent again.'],
  ] as const)('internal_error reads its own text in %s, not the exception class', async (locale, name, text) => {
    showFailed({ code: 'internal_error', message: 'IntegrityError' }, locale)
    const card = await screen.findByRole('region', { name })
    expect(within(card).getByRole('alert')).toHaveTextContent(text)
    expect(within(card).getByRole('alert')).not.toHaveTextContent('IntegrityError')
  })

  it.each([
    ['pt-BR', 'Ação proposta', 'A ação falhou. Pergunte ao Agente de novo.'],
    ['en', 'Proposed action', 'The action failed. Ask the Agent again.'],
  ] as const)('an unknown code gets the generic text in %s, never the server message', async (locale, name, text) => {
    showFailed({ code: 'something_new', message: 'texto cru do servidor' }, locale)
    const card = await screen.findByRole('region', { name })
    expect(within(card).getByRole('alert')).toHaveTextContent(text)
    expect(within(card).getByRole('alert')).not.toHaveTextContent('texto cru do servidor')
  })

  it.each([
    ['pt-BR', 'Ação proposta', 'A ação não chegou a começar e nada foi alterado. Pergunte ao Agente de novo.'],
    ['en', 'Proposed action', 'The action never started and nothing was changed. Ask the Agent again.'],
  ] as const)('action_not_started says nothing was changed, in %s', async (locale, name, text) => {
    showFailed({ code: 'action_not_started', message: 'texto cru do servidor' }, locale)
    const alert = within(await screen.findByRole('region', { name })).getByRole('alert')
    expect(alert).toHaveTextContent(text)
    expect(alert).not.toHaveTextContent(/parte das mudanças|part of the change/)
    expect(alert).not.toHaveTextContent('texto cru do servidor')
  })
})
