// Settings · Integrations: a row per program with its true state and the one action that fits it.
import type { Page } from '@playwright/test'
import { test, expect, calls } from './fixtures'

type Change = { id: string; action?: string | null; confirm?: boolean; line: Record<string, unknown> }

async function openTab(page: Page) {
  await page.locator('#open-help').click()
  await page.locator('#help-integrations').click()
  await expect(page.locator('#integrations > li').first()).toBeVisible()
}

/** Replace one integration of the simulated app by a single line, before the tab reads it. */
async function given(page: Page, { id, action = null, confirm = false, line }: Change) {
  await page.evaluate(
    (change) => {
      const mock = (window as unknown as { __mock: { state: { integrations: { id: string }[] } } }).__mock
      const item = mock.state.integrations.find((entry) => entry.id === change.id)!
      Object.assign(item, {
        action: change.action,
        confirm: change.confirm,
        lines: [{ name: null, note: null, reason: null, version: null, page: null, connect: false, folder: false, ...change.line }],
      })
    },
    { id, action, confirm, line },
  )
}

const row = (page: Page, id: string) => page.locator(`[data-integration="${id}"]`)

const sets = async (page: Page) =>
  (await calls(page)).filter((call) => call.command === 'set_integration').map((call) => call.args)

test('the tab opens from the tab bar and from the help menu, with a row per integration', async ({ open }) => {
  const page = await open()
  await page.keyboard.press('Control+,')
  await page.locator('[data-tab="integrations"]').click()
  await expect(page.locator('#integrations > li h5')).toHaveText([
    'Extensão do navegador',
    'Ditado no OpenCode',
    'Extensão do GNOME Shell',
  ])
  await expect(row(page, 'browser_extension').locator('[data-line]')).toHaveCount(3)
  await page.keyboard.press('Escape')
  await openTab(page)
  await expect(page.locator('[data-tab="integrations"]')).toHaveAttribute('aria-selected', 'true')
})

test('an integration that does not apply has no row', async ({ open }) => {
  const page = await open()
  await page.evaluate(() => {
    const mock = (window as unknown as { __mock: { state: { integrations: { id: string }[] } } }).__mock
    mock.state.integrations = mock.state.integrations.filter((item) => item.id !== 'gnome')
  })
  await openTab(page)
  await expect(page.locator('#integrations > li')).toHaveCount(2)
})

const STATES = [
  { id: 'opencode', state: 'not_found', note: 'opencode_not_found', action: null, label: 'Não encontrado neste computador', button: null },
  { id: 'opencode', state: 'installed', note: 'opencode_approval', action: 'turn_off', label: 'Instalada', button: 'Desligar' },
  { id: 'opencode', state: 'not_installed', note: null, action: 'install', label: 'Não instalada', button: 'Instalar' },
  { id: 'opencode', state: 'off', note: null, action: 'turn_on', label: 'Desligada aqui', button: 'Ligar' },
  { id: 'browser_extension', state: 'restart', note: 'browser_older', action: 'turn_off', label: 'Aguarda reiniciar', button: 'Desligar' },
  { id: 'gnome', state: 'approval', note: 'gnome_log_out', action: 'turn_off', label: 'Aguarda você', button: 'Desligar' },
  { id: 'gnome', state: 'unavailable', note: 'gnome_version', action: 'turn_off', label: 'Não disponível', button: 'Desligar' },
  { id: 'browser_extension', state: 'manual', note: 'browser_store', action: null, label: 'Instale à mão', button: null },
  { id: 'browser_extension', state: 'by_hand', note: 'browser_by_hand', action: 'turn_off', label: 'Carregada à mão', button: 'Desligar' },
  { id: 'browser_extension', state: 'duplicated', note: 'browser_duplicated', action: 'turn_off', label: 'Instalada duas vezes', button: 'Desligar' },
  { id: 'browser_extension', state: 'removed', note: 'browser_removed', action: 'turn_off', label: 'Removida no navegador', button: 'Desligar' },
]

for (const { id, state, note, action, label, button } of STATES) {
  test(`${id} · ${state}: the state, its next step and the one action`, async ({ open }) => {
    const page = await open()
    await given(page, { id, action, line: { id: 'x', state, note, page: 'chrome://extensions' } })
    await openTab(page)
    await expect(row(page, id).locator('.badge')).toHaveText(label)
    if (note) await expect(row(page, id).locator('[data-line]')).not.toContainText('integrations.note')
    const buttons = row(page, id).locator('button')
    if (button) await expect(buttons).toHaveText([button])
    else await expect(buttons).toHaveCount(0)
  })
}

test('a failure says why', async ({ open }) => {
  const page = await open()
  await given(page, { id: 'opencode', action: 'install', line: { id: 'x', state: 'failed', reason: 'Permission denied' } })
  await openTab(page)
  await expect(row(page, 'opencode')).toContainText('Falhou')
  await expect(row(page, 'opencode')).toContainText('Permission denied')
})

test('a change that fails is announced and the row stays', async ({ open }) => {
  const page = await open()
  await page.evaluate(() => {
    const mock = (window as unknown as { __mock: { state: Record<string, unknown> } }).__mock
    mock.state.integrationFailure = 'disco cheio'
  })
  await openTab(page)
  await row(page, 'opencode').getByRole('button', { name: /Desligar/ }).click()
  await expect(page.locator('#integrations-message')).toHaveText('disco cheio')
  await expect(row(page, 'opencode').locator('.badge')).toHaveText('Instalada')
})

test('turning off and on applies at once and keeps the focus on the action', async ({ open }) => {
  const page = await open()
  await openTab(page)
  const opencode = row(page, 'opencode')
  await opencode.getByRole('button', { name: 'Desligar: Ditado no OpenCode' }).press('Enter')
  await expect(opencode.locator('.badge')).toHaveText('Desligada aqui')
  const on = opencode.getByRole('button', { name: 'Ligar: Ditado no OpenCode' })
  await expect(on).toBeFocused()
  await on.press('Enter')
  await expect(opencode.locator('.badge')).toHaveText('Instalada')
  expect(await sets(page)).toEqual([
    { id: 'opencode', enabled: false },
    { id: 'opencode', enabled: true },
  ])
})

test('turning the browser extension off warns first, and can be given up', async ({ open }) => {
  const page = await open()
  await openTab(page)
  const extension = row(page, 'browser_extension')
  const off = extension.getByRole('button', { name: 'Desligar: Extensão do navegador' })
  await off.click()
  const dialog = extension.getByRole('alertdialog')
  await expect(dialog).toContainText('ainda não enviadas')
  await expect(dialog.getByRole('button', { name: 'Manter ligada' })).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  await expect(off).toBeFocused()
  await expect(page.locator('[data-view="settings"]')).toBeVisible()
  await off.click()
  await dialog.getByRole('button', { name: 'Manter ligada' }).click()
  expect(await sets(page)).toEqual([])

  await off.click()
  await dialog.getByRole('button', { name: 'Desligar e apagar' }).click()
  await expect(extension.locator('[data-line="edge"] .badge')).toHaveText('Desligada aqui')
  await expect(extension.locator('[data-line="edge"]')).toContainText('remove')
  expect(await sets(page)).toEqual([{ id: 'browser_extension', enabled: false }])
})

test('a browser line leads to connecting, shows the folder and says Firefox is not available', async ({ open }) => {
  const page = await open()
  await openTab(page)
  const extension = row(page, 'browser_extension')
  await extension.getByRole('button', { name: 'Conectar ao servidor: Microsoft Edge' }).click()
  await extension.getByRole('button', { name: 'Mostrar pasta: Google Chrome' }).click()
  await expect(extension.locator('.integration-folder')).toContainText('eclume-extension')
  await expect(extension.locator('[data-line="chrome"]')).toContainText('chrome://extensions')
  await expect(extension.locator('[data-line="firefox"]')).toContainText('ainda não está disponível')
  await expect(extension.locator('[data-line="firefox"] button')).toHaveCount(0)
  const made = (await calls(page)).map((call) => call.command)
  expect(made).toContain('open_extension_page')
  expect(made).toContain('browser_extension_folder')
})

test('the states follow the app while the tab is open', async ({ open }) => {
  const page = await open()
  await openTab(page)
  await given(page, { id: 'gnome', action: 'turn_off', line: { id: 'gnome', state: 'installed' } })
  await expect(row(page, 'gnome').locator('.badge')).toHaveText('Instalada', { timeout: 8_000 })
})

test('in English the strings come from the English catalog', async ({ open }) => {
  const page = await open()
  await openTab(page)
  await page.evaluate(() => {
    const mock = (window as unknown as { __mock: { state: { status: Record<string, unknown> } } }).__mock
    mock.state.status.locale = 'en'
  })
  await expect(row(page, 'opencode').getByRole('button')).toHaveText('Turn off')
  await expect(page.locator('#integrations')).not.toContainText('integrations.')
})
