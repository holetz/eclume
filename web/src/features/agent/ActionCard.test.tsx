import { screen, within } from '@testing-library/react'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { setLocale } from '../../i18n'
import { fixtures } from '../../test/fixtures'
import { mockFetch } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'

beforeAll(() => preloadRoute('/agente'))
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

  it("falls back to the server's message for any other code", async () => {
    showFailed({ code: 'rate_limited', message: 'Os resumos em aberto não liberaram a tempo.' })
    const card = await screen.findByRole('region', { name: 'Ação proposta' })
    expect(within(card).getByRole('alert')).toHaveTextContent('Os resumos em aberto não liberaram a tempo.')
  })
})
