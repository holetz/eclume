// A refused read of the fields while a field is being edited (#725): with the real query client, the open edit stays
// through the refusal, a later 5xx and the recovery.
import { act, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { fixtures } from '../../test/fixtures'
import { problem } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'
import { mockTranscriptApi, RECORDING_ID as RECORDING } from '../../test/transcriptApi'
import { fieldsKey } from './queries'

beforeAll(() => preloadRoute('/gravacoes/x'))

afterEach(() => vi.unstubAllGlobals())

function sequence(...answers: Array<() => unknown>) {
  let reads = 0
  return () => answers[Math.min(reads++, answers.length - 1)]()
}

describe.each([
  ['403', () => problem('forbidden', 403)],
  ['404', () => problem('not_found', 404)],
])('a %s on the fields while a field is open for editing', (_status, refusal) => {
  it('keeps the form and what was typed through the refusal, a later 503 and the recovery', async () => {
    const user = userEvent.setup()
    mockTranscriptApi({
      'GET /api/v1/recordings/:id/fields': sequence(
        () => fixtures.recordingFieldValues(),
        refusal,
        () => problem('unavailable', 503),
        () => fixtures.recordingFieldValues(),
      ),
    })
    const { client } = renderApp(`/gravacoes/${RECORDING}`)
    const section = await screen.findByRole('region', { name: 'Campos' })
    const tags = await within(section).findByRole('group', { name: 'Tags' })
    await user.click(within(tags).getByRole('button', { name: 'Editar Tags' }))
    await user.type(within(section).getByRole('textbox', { name: 'Tags' }), ', novo')
    const typed = (within(section).getByRole('textbox', { name: 'Tags' }) as HTMLInputElement).value
    expect(typed).toContain('novo')

    for (const step of ['refused', 'outage', 'recovered']) {
      await act(async () => {
        await client.refetchQueries({ queryKey: fieldsKey(RECORDING), exact: true })
        await new Promise((resolve) => setTimeout(resolve, 0))
      })
      expect(within(section).getByRole('textbox', { name: 'Tags' }), step).toHaveValue(typed)
    }
  })
})
