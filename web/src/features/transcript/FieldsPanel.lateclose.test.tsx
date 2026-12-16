// A field saved, then its form closed (Cancel or Esc), then the save fails: the form is gone, so the alert says so
// once; a form reopened afterwards does not show the old error. A save that fails with its form open keeps the error in
// the form (#746).
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { clearLateNotices } from '../../app/lateNotice'
import { fixtures } from '../../test/fixtures'
import { problem } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'
import { mockTranscriptApi, RECORDING_ID as FIRST } from '../../test/transcriptApi'

beforeAll(() => preloadRoute('/gravacoes/x'))

afterEach(() => {
  vi.unstubAllGlobals()
  clearLateNotices()
})

const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 50)))

async function savingTitle() {
  let open!: () => void
  const opened = new Promise<void>((resolve) => (open = resolve))
  const http = mockTranscriptApi({
    'PUT /api/v1/recordings/:id/fields/:field': async () => {
      await opened
      return problem('internal_error', 500)
    },
  })
  renderApp(`/gravacoes/${FIRST}`)
  const user = userEvent.setup()
  const section = await screen.findByRole('region', { name: 'Campos' })
  const edit = async () => {
    await user.click(within(await within(section).findByRole('group', { name: 'Título' })).getByRole('button', { name: 'Editar Título' }))
    return within(section).getByRole('textbox', { name: 'Título' })
  }
  await user.type(await edit(), 'ALTERADO')
  await user.click(within(section).getByRole('button', { name: 'Salvar' }))
  await waitFor(() => expect(http.requests('PUT /api/v1/recordings/:id/fields/:field')).toHaveLength(1))
  return { user, section, edit, open }
}

describe('a field save that fails after its form was closed', () => {
  it('Cancel: alerts once, naming the recording', async () => {
    const { user, section, open } = await savingTitle()
    await user.click(within(section).getByRole('button', { name: 'Cancelar' }))
    open()
    const notice = await screen.findByRole('alert')
    expect(notice).toHaveTextContent('Alinhamento do programa de lideranças')
    expect(notice).toHaveTextContent('não foram salvas')
    await settle()
    expect(screen.getAllByRole('alert')).toHaveLength(1)
  })

  it('Esc: alerts once', async () => {
    const { user, section, open } = await savingTitle()
    await user.click(within(section).getByRole('textbox', { name: 'Título' }))
    await user.keyboard('{Escape}')
    open()
    expect(await screen.findByRole('alert')).toHaveTextContent('não foram salvas')
    await settle()
    expect(screen.getAllByRole('alert')).toHaveLength(1)
  })

  it('close and reopen: the alert is shown and the reopened form shows no old error', async () => {
    const { user, section, edit, open } = await savingTitle()
    await user.click(within(section).getByRole('button', { name: 'Cancelar' }))
    await edit()
    open()
    await screen.findByText(/não foram salvas/)
    await settle()
    expect(within(section).queryByRole('alert')).not.toBeInTheDocument()
  })

  it('with the form still open the error stays in the form, with no second alert', async () => {
    const { open, section } = await savingTitle()
    open()
    await within(section).findByRole('alert')
    expect(screen.getAllByRole('alert')).toHaveLength(1)
  })
})

describe('a field saved again while its first save is in flight', () => {
  it.each(['succeeds', 'fails'])('the second save goes out only after the first %s, so the last one typed stays', async (first) => {
    let answerFirst!: () => void
    const firstAnswered = new Promise<void>((resolve) => (answerFirst = resolve))
    const sent: unknown[] = []
    mockTranscriptApi({
      'PUT /api/v1/recordings/:id/fields/:field': async (request) => {
        const { value } = (await request.json()) as { value: string }
        sent.push(value)
        if (sent.length === 1) {
          await firstAnswered
          if (first === 'fails') return problem('internal_error', 500)
        }
        const values = fixtures.recordingFieldValues()
        return { ...values, items: values.items.map((item) => (item.field.builtin === 'title' ? { ...item, value } : item)) }
      },
    })
    renderApp(`/gravacoes/${FIRST}`)
    const user = userEvent.setup()
    const section = await screen.findByRole('region', { name: 'Campos' })
    const save = async (text: string) => {
      await user.click(within(await within(section).findByRole('group', { name: 'Título' })).getByRole('button', { name: 'Editar Título' }))
      const input = within(section).getByRole('textbox', { name: 'Título' })
      await user.clear(input)
      await user.type(input, text)
      await user.click(within(section).getByRole('button', { name: 'Salvar' }))
    }
    await save('Primeiro')
    await waitFor(() => expect(sent).toEqual(['Primeiro']))
    await user.click(within(section).getByRole('button', { name: 'Cancelar' }))
    await save('Segundo')
    await settle()
    expect(sent).toEqual(['Primeiro'])
    answerFirst()
    await waitFor(() => expect(sent).toEqual(['Primeiro', 'Segundo']))
    await waitFor(() => expect(within(section).getByRole('group', { name: 'Título' })).toHaveTextContent('Segundo'))
    expect(within(section).queryByRole('textbox', { name: 'Título' })).not.toBeInTheDocument()
  })
})
