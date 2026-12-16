// What the fields panel itself keeps in memory after a refused read of the fields (#742, after #725): only the fields
// whose form is open, and nothing once the form closes. The state of the panel is read from the React fiber, because
// what is not on screen cannot be seen in the DOM.
import { act, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeAll, expect, it, vi } from 'vitest'
import { fixtures } from '../../test/fixtures'
import { problem } from '../../test/http'
import { preloadRoute, renderApp } from '../../test/render'
import { mockTranscriptApi, RECORDING_ID as RECORDING } from '../../test/transcriptApi'
import { fieldsKey } from './queries'

beforeAll(() => preloadRoute('/gravacoes/x'))

afterEach(() => vi.unstubAllGlobals())

const FIELD_TITLE = 'Revisão do contrato de manutenção'

interface Fiber {
  type?: { name?: string } | string
  return: Fiber | null
  alternate: Fiber | null
  stateNode: { current?: Fiber } | null
  memoizedState: { memoizedState: unknown; next: unknown } | null
}

/** What the `FieldsPanel` component keeps of the fields in its hooks, as text. */
function panelMemory(element: HTMLElement): string {
  const key = Object.keys(element).find((name) => name.startsWith('__reactFiber'))!
  let fiber = (element as unknown as Record<string, Fiber>)[key]
  while (fiber && !(typeof fiber.type === 'function' && (fiber.type as { name?: string }).name === 'FieldsPanel')) {
    fiber = fiber.return as Fiber
  }
  expect(fiber, 'FieldsPanel fiber').toBeTruthy()
  // React keeps two fibers per component (the shown tree and the one being worked on): take the one of the shown tree.
  let top = fiber
  while (top.return) top = top.return
  if (top.stateNode?.current !== top) fiber = fiber.alternate ?? fiber
  const parts: string[] = []
  for (let hook = fiber.memoizedState as { memoizedState: unknown; next: unknown } | null; hook; hook = hook.next as typeof hook) {
    const value = hook.memoizedState
    // Only what the panel keeps of the fields: a list of items (`known`) or the open forms (`drafts`).
    if (value === null || typeof value !== 'object' || Array.isArray(value)) continue
    const record = value as Record<string, unknown>
    const forms = Object.values(record).every((entry) => entry !== null && typeof entry === 'object' && 'text' in entry && 'item' in entry)
    if (!('items' in record) && !forms) continue
    parts.push(JSON.stringify(value))
  }
  return parts.join('\n')
}

it('after a refusal the panel keeps only the field being edited, and nothing once the edit closes', async () => {
  const user = userEvent.setup()
  let reads = 0
  mockTranscriptApi({
    'GET /api/v1/recordings/:id/fields': () => (reads++ === 0 ? fixtures.recordingFieldValues() : problem('not_found', 404)),
  })
  const { client } = renderApp(`/gravacoes/${RECORDING}`)
  const section = await screen.findByRole('region', { name: 'Campos' })
  expect(await within(section).findByText(FIELD_TITLE)).toBeInTheDocument()
  const tags = within(section).getByRole('group', { name: 'Tags' })
  await user.click(within(tags).getByRole('button', { name: 'Editar Tags' }))

  await act(async () => {
    await client.refetchQueries({ queryKey: fieldsKey(RECORDING), exact: true })
    await new Promise((resolve) => setTimeout(resolve, 0))
  })
  await within(section).findByRole('alert')
  expect(within(section).queryByText(FIELD_TITLE)).not.toBeInTheDocument()
  expect(within(section).getByRole('textbox', { name: 'Tags' })).toBeInTheDocument()
  expect(panelMemory(section)).not.toContain(FIELD_TITLE)

  await user.click(within(section).getByRole('button', { name: 'Cancelar' }))
  expect(within(section).queryByRole('textbox', { name: 'Tags' })).not.toBeInTheDocument()
  const kept = panelMemory(section)
  for (const item of fixtures.recordingFieldValues().items) {
    const text = JSON.stringify(item.value)
    if (item.value !== null && text !== '[]') expect(kept).not.toContain(text)
  }
})
