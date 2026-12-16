// A session that expires on the recording page, a server outage, and another account signing in on the same tab: with
// the real query client and the real sign-out path, nothing of the first account shows at any step (#720).
import { act, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, expect, it, vi } from 'vitest'
import { recordingKey, summaryKey, transcriptKey } from '../features/transcript/queries'
import { fixtures } from '../test/fixtures'
import { empty, problem } from '../test/http'
import { preloadRoute, renderApp } from '../test/render'
import { mockTranscriptApi, RECORDING_ID as RECORDING } from '../test/transcriptApi'
import { ME_KEY } from './session'

beforeAll(() => preloadRoute('/gravacoes/x', '/entrar'))

afterEach(() => {
  vi.unstubAllGlobals()
  window.sessionStorage.clear()
})

const TITLE = 'Alinhamento do programa de lideranças'
const SUMMARY = /Três turmas de 12 gestores cada/

it('a 401, then a 503, then another account signing in: nothing of the old account at any step', async () => {
  const transcriptId = fixtures.recordingTranscribed().transcript_id!
  let phase: 'a' | 'expired' | 'outage' | 'b' = 'a'
  const answer = (content: () => unknown) => () =>
    phase === 'a' ? content() : phase === 'expired' ? problem('unauthorized', 401) : phase === 'outage' ? problem('unavailable', 503) : problem('not_found', 404)
  const other = { ...fixtures.me(), user: { ...fixtures.me().user, id: 'outra-conta', name: 'Beatriz Souza' } }
  mockTranscriptApi({
    'GET /api/v1/me': () => (phase === 'a' ? fixtures.me() : phase === 'b' ? other : problem(phase === 'expired' ? 'unauthorized' : 'unavailable', phase === 'expired' ? 401 : 503)),
    'GET /api/v1/recordings/:id': answer(() => fixtures.recordingTranscribed()),
    'GET /api/v1/recordings/:id/summary': answer(() => fixtures.summaryState()),
    'GET /api/v1/transcripts/:id': answer(() => fixtures.transcript()),
    'POST /api/v1/auth/login': () => {
      phase = 'b'
      return empty(204)
    },
  })
  const { client } = renderApp(`/gravacoes/${RECORDING}`)
  const section = await screen.findByRole('region', { name: 'Resumo' })
  expect(await within(section).findByText(SUMMARY)).toBeInTheDocument()
  expect(await screen.findByRole('heading', { level: 1, name: TITLE })).toBeInTheDocument()

  const nothingOfTheOldAccount = () => {
    expect(screen.queryByRole('heading', { level: 1, name: TITLE })).not.toBeInTheDocument()
    expect(screen.queryByText(SUMMARY)).not.toBeInTheDocument()
    expect(screen.queryByText('Mariana Couto')).not.toBeInTheDocument()
    for (const key of [recordingKey(RECORDING), summaryKey(RECORDING), transcriptKey(transcriptId)]) {
      expect(client.getQueryData(key)).toBeUndefined()
    }
  }

  // 401: the session ends, the cache is cleared and the guard leads to the login.
  phase = 'expired'
  await act(async () => {
    await client.refetchQueries({ queryKey: recordingKey(RECORDING), exact: true })
    await new Promise((resolve) => setTimeout(resolve, 0))
  })
  await screen.findByLabelText('E-mail')
  nothingOfTheOldAccount()

  // 503: the session read fails during the outage.
  phase = 'outage'
  await act(async () => {
    await client.refetchQueries({ queryKey: ME_KEY, exact: true })
    await new Promise((resolve) => setTimeout(resolve, 0))
  })
  nothingOfTheOldAccount()

  // Another account signs in: the recording page it lands on never shows the first account's content.
  await userEvent.type(await screen.findByLabelText('E-mail'), 'beatriz@example.com')
  await userEvent.type(screen.getByLabelText('Senha'), 'segredo-forte')
  await userEvent.click(screen.getByRole('button', { name: 'Entrar' }))
  await screen.findByText('Beatriz Souza')
  nothingOfTheOldAccount()
  await screen.findByRole('alert')
  nothingOfTheOldAccount()
})
