// Before #733 the summary draft of recording A could be stored under recording B in the tab's storage, and it survives
// a reload and a deploy. A stored draft carries the recording and the summary it was typed for; one that does not
// match, or comes from the format that carried no such mark, is never offered as if it belonged to this summary (#736).
// Through the real page, route and query client, with the storage as the old code left it.
import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { fixtures } from '../../test/fixtures'
import { preloadRoute, renderApp } from '../../test/render'
import { mockTranscriptApi, RECORDING_ID as RECORDING } from '../../test/transcriptApi'

beforeAll(() => preloadRoute('/gravacoes/x'))

afterEach(() => {
  vi.unstubAllGlobals()
  window.sessionStorage.clear()
})

const KEY = `eclume-resumo-rascunho:${RECORDING}`
const MARK = `${KEY}:origem`
const OTHER = '01928f3a-1c00-7a00-8001-000000000401'
const A_TEXT = '# Texto da gravação A'

async function openEditor() {
  const section = await screen.findByRole('region', { name: 'Resumo' })
  await userEvent.click(within(section).getByRole('button', { name: 'Editar' }))
  return screen.getByRole('region', { name: 'Editando o resumo' })
}

const current = () => fixtures.summaryState().current!

describe('a stored summary draft that does not belong to this summary', () => {
  it('one from the old format, with no mark, is not offered: the editor opens on the summary, with a notice', async () => {
    window.sessionStorage.setItem(KEY, JSON.stringify({ base_version: 2, content_md: A_TEXT }))
    mockTranscriptApi()
    renderApp(`/gravacoes/${RECORDING}`)
    const editor = await openEditor()
    expect(within(editor).getByRole('textbox')).toHaveValue(current().content_md)
    expect(within(editor).queryByDisplayValue(A_TEXT)).not.toBeInTheDocument()
    expect(within(editor).getByRole('status')).toHaveTextContent('Um rascunho guardado antes da atualização não pôde ser ligado a este resumo')
    expect(window.sessionStorage.getItem(KEY)).toBeNull()
  })

  it('one marked for another recording is not offered', async () => {
    window.sessionStorage.setItem(KEY, JSON.stringify({ base_version: 2, content_md: A_TEXT }))
    window.sessionStorage.setItem(MARK, JSON.stringify({ recording_id: OTHER, summary_id: current().id }))
    mockTranscriptApi()
    renderApp(`/gravacoes/${RECORDING}`)
    const editor = await openEditor()
    expect(within(editor).getByRole('textbox')).toHaveValue(current().content_md)
    expect(window.sessionStorage.getItem(KEY)).toBeNull()
  })

  it('one typed for another summary of the same version is not offered', async () => {
    window.sessionStorage.setItem(KEY, JSON.stringify({ base_version: 2, content_md: A_TEXT }))
    window.sessionStorage.setItem(MARK, JSON.stringify({ recording_id: RECORDING, summary_id: OTHER }))
    mockTranscriptApi()
    renderApp(`/gravacoes/${RECORDING}`)
    const editor = await openEditor()
    expect(within(editor).getByRole('textbox')).toHaveValue(current().content_md)
  })

  it('a genuine draft, written by this editor, comes back after reloading with no notice', async () => {
    const user = userEvent.setup()
    mockTranscriptApi()
    const first = renderApp(`/gravacoes/${RECORDING}`)
    const text = within(await openEditor()).getByRole('textbox')
    await user.clear(text)
    await user.type(text, '# Rascunho legítimo')
    await vi.waitFor(() =>
      expect(JSON.parse(window.sessionStorage.getItem(MARK) ?? 'null')).toEqual({
        recording_id: RECORDING,
        summary_id: current().id,
      }),
    )
    first.unmount()
    renderApp(`/gravacoes/${RECORDING}`)
    const editor = await openEditor()
    expect(within(editor).getByRole('textbox')).toHaveValue('# Rascunho legítimo')
    expect(within(editor).queryByRole('status')).not.toBeInTheDocument()
  })
})
