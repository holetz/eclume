// What the meeting track says, on the recording page: accepting and refusing a suggested name and the split
// offer (holetz/eclume#808). Against the contract mock; the meeting routes are kept here, as the server keeps
// them, because the mock keeps no state.
import { expect, test, type Page } from '@playwright/test'

const RECORDING = '01928f3a-1c00-7a00-8000-000000000401'

const track = (id: string, split: number | null) => ({
  id,
  platform: 'teams',
  title: 'Project weekly',
  started_at: '2026-01-15T13:00:00Z',
  ended_at: '2026-01-15T13:42:00Z',
  state: 'closed',
  parts: [1],
  turn_count: 2,
  recording_id: RECORDING,
  title_applied: false,
  speakers: [],
  split_at_ms: split,
  expires_at: null,
})

async function meeting(page: Page) {
  const sent: { what: string; body: unknown }[] = []
  let names = [
    { speaker_id: 'S3', name: 'Sam Sample', people: [] },
    { speaker_id: 'S2', name: 'Alex Example', people: [] },
  ]
  const listing = () => ({ items: [track('a', null), track('b', 60_000)], title_from_meeting: false, names })
  await page.context().addCookies([
    { name: 'eclume_session', value: 'e2e', url: test.info().project.use.baseURL! },
    { name: 'eclume_csrf', value: 'csrf-e2e', url: test.info().project.use.baseURL! },
  ])
  await page.route('**/api/v1/recordings/*/meeting-tracks', (route) => route.fulfill({ json: listing() }))
  await page.route('**/api/v1/recordings/*/meeting-names/*', async (route) => {
    const body = route.request().postDataJSON() as { speaker_id: string }
    sent.push({ what: route.request().url().split('/').pop()!, body })
    names = names.filter((name) => name.speaker_id !== body.speaker_id)
    await route.fulfill({ json: listing() })
  })
  await page.goto(`/gravacoes/${RECORDING}`)
  return sent
}

test('accepts and refuses a suggestion', async ({ page }) => {
  const sent = await meeting(page)
  await page.getByRole('link', { name: 'A reunião sugere nomes para 2 locutores' }).click()
  const speakers = page.getByRole('region', { name: 'Locutores' })

  await speakers.getByRole('button', { name: /Usar o nome Sam Sample/ }).click()
  await expect(speakers.getByText('Sam Sample')).toHaveCount(0)
  await speakers.getByRole('button', { name: /Recusar o nome Alex Example/ }).click()
  await expect(speakers.getByText('Alex Example')).toHaveCount(0)

  expect(sent).toEqual([
    { what: 'accept', body: { speaker_id: 'S3', name: 'Sam Sample', person_id: null } },
    { what: 'refuse', body: { speaker_id: 'S2', name: 'Alex Example' } },
  ])
})

test('offers the split at the second call', async ({ page }) => {
  await meeting(page)
  await page.getByRole('button', { name: 'Dividir ali…' }).click()
  await expect(page.getByRole('dialog').getByRole('combobox', { name: 'Cortar em' })).toHaveValue('60000')
})
