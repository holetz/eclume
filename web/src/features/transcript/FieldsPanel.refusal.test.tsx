// A refused read of the fields (#725, after #713 and #720), with the real query client: the refused values leave the
// screen and the cache and never come back on a later 5xx or on reopening the page; a field form already open keeps what
// was typed through the refusal, a later 5xx and the recovery.
import { act, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { fixtures } from '../../test/fixtures'
import { problem } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'
import { mockTranscriptApi, RECORDING_ID as RECORDING } from '../../test/transcriptApi'
import { fieldsKey } from './queries'

beforeAll(() => preloadRoute('/gravacoes/x', '/pessoas'))

afterEach(() => vi.unstubAllGlobals())

const FIELD_TITLE = 'Revisão do contrato de manutenção'

function sequence(...answers: Array<() => unknown>) {
  let reads = 0
  return () => answers[Math.min(reads++, answers.length - 1)]()
}

async function reread(client: ReturnType<typeof renderApp>['client']) {
  await act(async () => {
    await client.refetchQueries({ queryKey: fieldsKey(RECORDING), exact: true })
    await new Promise((resolve) => setTimeout(resolve, 0))
  })
}

describe.each([
  ['403', () => problem('forbidden', 403)],
  ['404', () => problem('not_found', 404)],
  ['410', () => problem('gone', 410)],
])('a %s on the fields', (_status, refusal) => {
  it('without an open edit: the refused values leave the screen and the cache, and a 5xx or reopening never brings them back', async () => {
    mockTranscriptApi({
      'GET /api/v1/recordings/:id/fields': sequence(
        () => fixtures.recordingFieldValues(),
        refusal,
        () => problem('unavailable', 503),
      ),
    })
    const { client, router } = renderApp(`/gravacoes/${RECORDING}`)
    const section = await screen.findByRole('region', { name: 'Campos' })
    expect(await within(section).findByText(FIELD_TITLE)).toBeInTheDocument()

    await reread(client)
    await within(section).findByRole('alert')
    expect(within(section).queryByText(FIELD_TITLE)).not.toBeInTheDocument()
    expect(client.getQueryData(fieldsKey(RECORDING))).toBeUndefined()

    await reread(client)
    expect(within(section).queryByText(FIELD_TITLE)).not.toBeInTheDocument()
    expect(client.getQueryData(fieldsKey(RECORDING))).toBeUndefined()

    await act(async () => {
      await router.navigate('/pessoas')
    })
    await act(async () => {
      await router.navigate(`/gravacoes/${RECORDING}`)
    })
    const reopened = await screen.findByRole('region', { name: 'Campos' })
    await within(reopened).findByRole('alert')
    expect(within(reopened).queryByText(FIELD_TITLE)).not.toBeInTheDocument()
    expect(client.getQueryData(fieldsKey(RECORDING))).toBeUndefined()
  })

  it('with an open edit: the form and what was typed stay through the refusal, a later 503 and the recovery, and the other values still leave', async () => {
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

    await reread(client)
    expect(within(section).getByRole('textbox', { name: 'Tags' })).toHaveValue(typed)
    expect(within(section).queryByText(FIELD_TITLE)).not.toBeInTheDocument()
    expect(client.getQueryData(fieldsKey(RECORDING))).toBeUndefined()

    await reread(client)
    expect(within(section).getByRole('textbox', { name: 'Tags' })).toHaveValue(typed)
    expect(within(section).queryByText(FIELD_TITLE)).not.toBeInTheDocument()

    await reread(client)
    expect(within(section).getByRole('textbox', { name: 'Tags' })).toHaveValue(typed)
    expect(await within(section).findByText(FIELD_TITLE)).toBeInTheDocument()
  })
})
