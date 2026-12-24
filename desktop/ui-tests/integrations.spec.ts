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
  await expect(on).not.toHaveAttribute('aria-disabled', 'true')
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

type Mock = { __mock: { state: Record<string, unknown> } }

const set = (page: Page, values: Record<string, unknown>) =>
  page.evaluate((entries) => Object.assign((window as unknown as Mock).__mock.state, entries), values)

const reads = async (page: Page) => (await calls(page)).filter((call) => call.command === 'integrations').length

test('a change that never answers holds only its own integration, and reopening the tab reads again', async ({ open }) => {
  const page = await open()
  await openTab(page)
  await set(page, { integrationHangs: true })
  const action = row(page, 'opencode').locator('[data-key="opencode:primary"]')
  await action.click()
  await expect(action).toHaveAttribute('aria-disabled', 'true')
  await expect(row(page, 'gnome').locator('[data-key="gnome:primary"]')).not.toHaveAttribute('aria-disabled', 'true')
  await page.locator('[data-tab="general"]').click()
  const before = await reads(page)
  await page.locator('[data-tab="integrations"]').click()
  await expect(action).toHaveText('Desligar')
  await expect(action).not.toHaveAttribute('aria-disabled', 'true')
  expect(await reads(page)).toBeGreaterThan(before)
})

test('a reading that never answers shows that it is reading and is not piled up', async ({ open, page }) => {
  await page.clock.install()
  await open()
  await set(page, { integrationsReads: ['never'] })
  await page.locator('#open-help').click()
  await page.locator('#help-integrations').click()
  await expect(page.locator('#integrations-loading')).toBeVisible()
  await page.clock.runFor(10_000)
  expect(await reads(page)).toBe(1)
})

test('a good reading clears the message of a failed one', async ({ open, page }) => {
  await page.clock.install()
  await open()
  await set(page, { integrationsReads: ['sem acesso'] })
  await page.locator('#open-help').click()
  await page.locator('#help-integrations').click()
  await expect(page.locator('#integrations-message')).toHaveText('sem acesso')
  await page.clock.runFor(3_500)
  await expect(page.locator('#integrations > li')).toHaveCount(3)
  await expect(page.locator('#integrations-message')).toBeHidden()
})

test('the action of the whole integration sits by its title', async ({ open }) => {
  const page = await open()
  await openTab(page)
  for (const id of ['browser_extension', 'opencode', 'gnome']) {
    await expect(row(page, id).locator('.integration-head [data-key$=":primary"]')).toHaveCount(1)
  }
})

test('a double click changes once', async ({ open }) => {
  const page = await open()
  await openTab(page)
  await row(page, 'opencode').locator('[data-key="opencode:primary"]').dblclick()
  await expect(row(page, 'opencode').locator('.badge')).toHaveText('Desligada aqui')
  expect(await sets(page)).toEqual([{ id: 'opencode', enabled: false }])
})

test('only a change of state is announced', async ({ open, page }) => {
  await page.clock.install()
  await open()
  await openTab(page)
  const announcer = page.locator('#integrations-announcer')
  await expect(announcer).toHaveAttribute('aria-live', 'polite')
  await page.clock.runFor(3_500)
  await expect(announcer).toBeEmpty()
  await given(page, { id: 'gnome', action: 'turn_off', line: { id: 'gnome', state: 'installed' } })
  await page.clock.runFor(3_500)
  await expect(announcer).toHaveText('Extensão do GNOME Shell: Instalada')
})

const NEXT_STEPS = [
  { id: 'gnome', state: 'disabled_in_gnome', note: 'gnome_turn_on', label: 'Desligada no GNOME', says: 'Ligue por aqui' },
  { id: 'gnome', state: 'unavailable', note: 'gnome_version', label: 'Não disponível', says: 'segurar pode não funcionar. O texto vai para a área de transferência, o indicador não aparece' },
  { id: 'gnome', state: 'failed', note: 'gnome_silent', label: 'Falhou', says: 'não respondeu' },
  { id: 'gnome', state: 'failed', note: 'gnome_error', label: 'Falhou', says: 'Saia da sessão' },
  { id: 'opencode', state: 'failed', note: 'opencode_left', label: 'Falhou', says: 'Desligue de novo' },
  { id: 'browser_extension', state: 'disabled_in_browser', note: 'browser_disabled', label: 'Desligada no navegador', says: 'edge://extensions' },
  { id: 'browser_extension', state: 'by_hand', note: 'browser_by_hand_off', label: 'Carregada à mão', says: 'continua aí' },
  { id: 'browser_extension', state: 'manual', note: 'browser_store', label: 'Instale à mão', says: 'não procura navegadores' },
]

for (const { id, state, note, label, says } of NEXT_STEPS) {
  test(`${id} · ${note}: says what is so and what to do`, async ({ open }) => {
    const page = await open()
    await given(page, { id, action: 'turn_on', line: { id: 'x', state, note, page: 'edge://extensions' } })
    await openTab(page)
    await expect(row(page, id).locator('.badge')).toHaveText(label)
    await expect(row(page, id).locator('[data-line]')).toContainText(says)
  })
}

const KEY_NOTES = [
  { note: 'browser_key_damaged', says: 'não a troca' },
  { note: 'browser_key_missing', says: 'sumiu' },
]

for (const { note, says } of KEY_NOTES) {
  test(`${note} at 380 x 420: says what to do, and turning off asks`, async ({ open }) => {
    const page = await open()
    await page.setViewportSize({ width: 380, height: 420 })
    const reason = '/home/ana/.local/share/eclume/browser-extension/signing-key.pk8'
    await given(page, {
      id: 'browser_extension',
      action: 'turn_off',
      confirm: true,
      line: { id: 'edge', name: 'Microsoft Edge', state: 'failed', note, reason },
    })
    await openTab(page)
    const extension = row(page, 'browser_extension')
    await expect(extension.locator('[data-line]')).toContainText(says)
    await expect(extension.locator('[data-line]')).toContainText(reason)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
    const overflowing = await extension.evaluate((node) => node.scrollWidth > node.clientWidth)
    expect(overflowing).toBe(false)
    await extension.getByRole('button', { name: 'Desligar: Extensão do navegador' }).click()
    await expect(extension.getByRole('alertdialog')).toContainText('ainda não enviadas')
  })
}
