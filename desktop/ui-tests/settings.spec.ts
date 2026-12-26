import { test, expect, calls } from './fixtures'
import type { Page } from '@playwright/test'

type Input = Record<string, unknown> & { policies: Record<string, string> }

async function lastInput(page: Page): Promise<Input> {
  return page.evaluate(() => (window as unknown as { __mock: { state: { lastInput: Input } } }).__mock.state.lastInput)
}

test("Ctrl+, opens General with Appearance, Startup and Notifications; Meetings only has detection", async ({ open }) => {
  const page = await open()
  await page.keyboard.press('Control+,')
  await expect(page.locator('[data-view="settings"]')).toBeVisible()
  await expect(page.locator('[role="tab"]')).toHaveText(['Geral', 'Reuniões', 'Áudio', 'Ditado', 'Armazenamento', 'Pasta', 'Integrações', 'Servidor'])
  await expect(page.locator('[data-tab="general"]')).toHaveAttribute('aria-selected', 'true')
  await expect(page.locator('[data-panel="general"] .kicker')).toHaveText(['Aparência', 'Início', 'Avisos', 'Atualizações'])
  await expect(page.locator('[data-panel="meetings"]')).toBeHidden()
  await page.locator('[data-tab="meetings"]').click()
  await expect(page.locator('[data-panel="general"]')).toBeHidden()
  await expect(page.locator('[data-panel="meetings"] #theme, [data-panel="meetings"] #notify-summary')).toHaveCount(0)
})

test("Meetings has all 8 apps, DS subtitles and each app’s policy", async ({ open }) => {
  const page = await open()
  await page.keyboard.press('Control+,')
  await page.locator('[data-tab="meetings"]').click()
  await expect(page.locator('[data-tab="meetings"]')).toHaveAttribute('aria-selected', 'true')
  await expect(page.locator('#detect')).toBeChecked()
  const rows = page.locator('#apps .list-row')
  await expect(rows).toHaveCount(8)
  await expect(rows.locator('.list-row-title')).toHaveText([
    'Microsoft Teams',
    'Zoom',
    'Google Meet',
    'Webex',
    'Slack',
    'WhatsApp',
    'Navegador',
    'Outro app',
  ])
  await expect(rows.nth(4).locator('.list-row-sub')).toHaveText('Chamadas')
  await expect(rows.nth(5).locator('.list-row-sub')).toHaveText('App ou aba do WhatsApp Web')
  await expect(rows.nth(6).locator('.list-row-sub')).toHaveText('Microfone em uso, reunião não reconhecida')
  await expect(rows.nth(7).locator('input[value="ignore"]')).toBeChecked()
  await expect(rows.first().locator('.seg-opt')).toHaveText(['Gravar', 'Confirmar', 'Ignorar'])
})

test("General: processing completion notifications start enabled and save immediately", async ({ open }) => {
  const page = await open()
  await page.locator('#open-settings').click()
  await expect(page.locator('#notify-summary')).toBeChecked()
  await page.locator('label.switch', { hasText: 'Avisar quando uma gravação terminar de processar' }).click()
  await expect(page.locator('#notify-summary')).not.toBeChecked()
  expect((await lastInput(page)).notify_summary).toBe(false)
})

test("General: recent recordings in the window default to 5 and save immediately", async ({ open }) => {
  const page = await open()
  await page.locator('#open-settings').click()
  await expect(page.locator('label[for="recent-count"]')).toHaveText('Gravações recentes na janela')
  await expect(page.locator('#recent-count')).toHaveValue('5')
  await expect(page.locator('#recent-count option')).toHaveText(['Ocultar', '3', '5', '10'])
  await page.locator('#recent-count').selectOption('10')
  await expect.poll(async () => (await lastInput(page)).recent_count).toBe(10)
})

test("General: tray recent recordings default to 1, separate from the window, and save immediately", async ({
  open,
}) => {
  const page = await open()
  await page.locator('#open-settings').click()
  await expect(page.locator('label[for="recent-tray-count"]')).toHaveText(
    'Gravações recentes no menu da bandeja',
  )
  await expect(page.locator('#recent-tray-count')).toHaveValue('1')
  await expect(page.locator('#recent-tray-count option')).toHaveText(['Ocultar', '1', '3', '5'])
  await page.locator('#recent-tray-count').selectOption('3')
  await expect.poll(async () => (await lastInput(page)).tray_recent_count).toBe(3)
  // The window count stays as it was: omitted from the input, it keeps the current value.
  expect((await lastInput(page)).recent_count).toBeUndefined()
  await expect(page.locator('#recent-count')).toHaveValue('5')
  await page.locator('#recent-tray-count').selectOption('0')
  await expect.poll(async () => (await lastInput(page)).tray_recent_count).toBe(0)
})

test("General: autostart starts enabled and saves immediately", async ({ open }) => {
  const page = await open()
  await page.locator('#open-settings').click()
  await expect(page.locator('#start-with-the-system')).toBeChecked()
  await page.locator('label.switch', { hasText: 'Iniciar com o computador' }).click()
  await expect(page.locator('#start-with-the-system')).not.toBeChecked()
  expect((await lastInput(page)).autostart).toBe(false)
})

test("policy changes, disabling detection and restoring defaults save immediately", async ({ open }) => {
  const page = await open()
  await page.locator('#open-settings').click()
  await page.locator('[data-tab="meetings"]').click()
  const zoom = page.locator('#apps .list-row[data-app="zoom"]')
  await zoom.locator('.seg-opt', { hasText: 'Gravar' }).click()
  await expect(zoom.locator('input[value="auto"]')).toBeChecked()
  expect((await lastInput(page)).policies.zoom).toBe('auto')

  await page.locator('.switch', { hasText: 'Detectar reuniões' }).click()
  await expect(page.locator('#detect')).not.toBeChecked()
  expect((await lastInput(page)).detection_enabled).toBe(false)

  await page.locator('#restore-defaults').click()
  await expect(zoom.locator('input[value="ask"]')).toBeChecked()
  const input = await lastInput(page)
  expect(input.policies).toEqual({
    teams: 'ask',
    zoom: 'ask',
    meet: 'ask',
    webex: 'ask',
    slack: 'ask',
    whatsapp: 'ask',
    navegador: 'ask',
    outro: 'ignore',
  })
})

test("Meetings: Stop forgotten recordings starts on with 3 min, 15 min and 4 h, and saves immediately", async ({ open }) => {
  const page = await open()
  await page.locator('#open-settings').click()
  await page.locator('[data-tab="meetings"]').click()
  await expect(page.locator('#guard-enabled')).toBeChecked()
  const rows = page.locator('#guard-thresholds .list-row')
  await expect(rows.locator('.list-row-title')).toHaveText(['Depois que a reunião acaba', 'Sem voz', 'Mais longa que'])
  await expect(page.locator('#guard-meeting-over .seg-opt')).toHaveText(['3 min', '5 min', '10 min', 'Nunca'])
  await expect(page.locator('input[name="guard-meeting-over"][value="3"]')).toBeChecked()
  await expect(page.locator('input[name="guard-silence"][value="15"]')).toBeChecked()
  await expect(page.locator('input[name="guard-max-hours"][value="4"]')).toBeChecked()

  await page.locator('#guard-silence .seg-opt', { hasText: 'Nunca' }).click()
  await expect(page.locator('input[name="guard-silence"][value="never"]')).toBeChecked()
  expect((await lastInput(page)).guard).toEqual({ enabled: true, meeting_over_minutes: 3, silence_minutes: null, max_hours: 4 })
  await page.locator('#guard-max-hours .seg-opt', { hasText: '8 h' }).click()
  await expect.poll(async () => ((await lastInput(page)).guard as { max_hours: number }).max_hours).toBe(8)

  await page.locator('.switch', { hasText: 'Parar gravações esquecidas' }).click()
  await expect(page.locator('#guard-enabled')).not.toBeChecked()
  await expect(page.locator('#guard-thresholds')).toBeHidden()
  expect((await lastInput(page)).guard).toEqual({ enabled: false, meeting_over_minutes: 3, silence_minutes: null, max_hours: 8 })
})

test("Meetings: When the meeting changes starts By origin and saves immediately", async ({ open }) => {
  const page = await open()
  await page.locator('#open-settings').click()
  await page.locator('[data-tab="meetings"]').click()
  await expect(page.locator('#on-change .seg-opt')).toHaveText(['Pela origem', 'Dividir', 'Perguntar', 'Ignorar'])
  await expect(page.locator('input[name="on-change"][value="by_origin"]')).toBeChecked()
  await expect(page.locator('#on-change-hint')).toContainText('Gravações automáticas viram uma por reunião')

  await page.locator('#on-change .seg-opt', { hasText: 'Perguntar' }).click()
  await expect(page.locator('input[name="on-change"][value="ask"]')).toBeChecked()
  await expect.poll(async () => (await lastInput(page)).on_change).toBe('ask')
  await expect(page.locator('#on-change-hint')).toHaveText('Sempre pergunta antes de dividir. Um marcador sempre fica onde a reunião mudou.')
})

test("Storage: three retention choices, local folder, space and retry", async ({ open }) => {
  const page = await open()
  await page.locator('#open-settings').click()
  await page.locator('[data-tab="storage"]').click()
  await expect(page.locator('[data-panel="storage"]')).toBeVisible()
  await expect(page.locator('[data-panel="general"]')).toBeHidden()
  await expect(page.locator('input[name="retention"][value="days"]')).toBeChecked()
  await expect(page.locator('#retention-days')).toHaveValue('7')
  await expect(page.locator('#folder-local')).toHaveText('/home/ana/.local/share/eclume/gravacoes')
  await expect(page.locator('#space-used')).toHaveText('3 gravações · 41 MB neste computador')

  await page.locator('.choice', { hasText: 'Manter para sempre' }).click()
  await expect(page.locator('#retention-days')).toBeDisabled()
  expect((await lastInput(page)).retention_days).toBeNull()

  await page.locator('.choice', { hasText: 'Apagar a cópia local' }).click()
  expect((await lastInput(page)).retention_days).toBe(0)

  await page.locator('.choice', { hasText: 'Manter por alguns dias' }).click()
  await page.locator('#retention-days').fill('30')
  await page.locator('#retention-days').press('Enter')
  await expect.poll(async () => (await lastInput(page)).retention_days).toBe(30)

  await page.locator('#retention-days').fill('4000')
  await page.locator('#retention-days').press('Enter')
  await expect(page.locator('#config-notice')).toContainText('Use de 1 a 3650 dias.')

  await page.locator('#show-folder').click()
  await page.locator('#retry').click()
  await expect(page.locator('#config-notice')).toContainText('As falhas vão ser enviadas de novo.')
  const commands = (await calls(page)).map((c) => c.command)
  expect(commands).toContain('open_data_dir')
  expect(commands).toContain('sync_now')
})

test("Server: account sign-out, address, extra CA dialog and connection test", async ({ open }) => {
  const page = await open()
  await page.locator('#open-settings').click()
  await page.locator('[data-tab="server"]').click()
  await expect(page.locator('#server-account')).toHaveText('ana@exemplo.com.br')
  await expect(page.locator('#server-account-sub')).toHaveText('Conectado ao eclume em 192.0.2.10')
  await expect(page.locator('#server-sign-in')).toBeHidden()
  await expect(page.locator('#server-address')).toHaveValue('https://192.0.2.10:8443')
  // The PAT paste field was removed from the screen.
  await expect(page.locator('#server-token')).toHaveCount(0)

  await page.locator('#server-test').click()
  await expect(page.locator('#server-connection')).toHaveText('Conectado · último envio 10:38')
  await expect(page.locator('#server-connection')).toHaveAttribute('data-status', 'synced')

  await page.locator('#server-address').fill('sem-esquema')
  await page.locator('#server-save').click()
  await expect(page.locator('#config-notice.alert-error')).toContainText('endereço inválido')

  await page.locator('[data-panel="server"] .disclosure summary').click()
  await expect(page.locator('#server-ca')).toHaveText('Nenhuma')
  await page.locator('#server-ca-choose').click()
  await expect(page.locator('#server-ca')).toHaveText('/home/ana/caddy-root.pem')
  await page.locator('#server-address').fill('https://eclume.local:8443')
  await page.locator('#server-save').click()
  await expect(page.locator('#config-notice.alert-success')).toContainText('Configurações do servidor salvas.')
  const input = await lastInput(page)
  expect(input.web_url).toBe('https://eclume.local:8443')
  expect(input.ca_path).toBe('/home/ana/caddy-root.pem')
  expect(input.api_url).toBeNull()
  expect(input.pat).toBeUndefined()

  await page.locator('#server-sign-out').click()
  await expect(page.locator('[data-view="first-run"]')).toBeVisible()
  expect((await calls(page)).map((c) => c.command)).toContain('sign_out')
})

for (const [locale, text] of [
  ['pt-BR', { hint: /não consegue ler a sua credencial no chaveiro do sistema/, error: 'O chaveiro do sistema está bloqueado.', connected: /^Conectado ao eclume/, upload: /^Conectado/ }],
  ['en', { hint: /cannot read your credential from the system keyring/, error: 'The system keyring is locked.', connected: /^Connected to eclume/, upload: /^Connected/ }],
] as const) {
  test(`Server with the keyring unavailable: neither connected nor signed out (${locale})`, async ({ page, open }) => {
    await page.addInitScript((value) => {
      ;(window as unknown as { __MOCK_LOCALE: string }).__MOCK_LOCALE = value
    }, locale)
    await open('keyring')
    // Not a first run: the account and the reason stay on the main window.
    await expect(page.locator('[data-view="home"]')).toBeVisible()
    await expect(page.locator('#account-name')).toHaveText('ana@exemplo.com.br')
    await expect(page.locator('#notice-text')).toHaveText(text.error)

    await page.locator('#account-action').click()
    await expect(page.locator('#server-account')).toHaveText('ana@exemplo.com.br')
    await expect(page.locator('#server-account-sub')).toHaveText(text.hint)
    await page.locator('#server-test').click()
    await expect(page.locator('#config-notice.alert-error')).toContainText(text.error)
    await expect(page.locator('#server-connection')).toBeHidden()
    await expect(page.locator('#server-account-sub')).toHaveText(text.hint)

    // It is back: the open tab follows by itself, and the test says connected.
    await page.evaluate(() => (window as unknown as { __mock: { scenario: (name: string) => void } }).__mock.scenario('keyringBack'))
    await expect(page.locator('#server-account-sub')).toHaveText(text.connected)
    await page.locator('#server-test').click()
    await expect(page.locator('#server-connection')).toHaveText(text.upload)
    await expect(page.locator('#server-connection')).toBeVisible()

    // It goes away again: the earlier "connected" does not stay on the tab.
    await page.evaluate(() => (window as unknown as { __mock: { scenario: (name: string) => void } }).__mock.scenario('keyring'))
    await expect(page.locator('#server-account-sub')).toHaveText(text.hint)
    await expect(page.locator('#server-connection')).toBeHidden()
  })
}

test("Server with a legacy PAT: stays connected and offers email and password sign-in", async ({ open }) => {
  const page = await open('pat')
  await expect(page.locator('#account-name')).toHaveText('Conectado com um token pessoal')
  await page.locator('#account-action').click()
  await expect(page.locator('[data-tab="server"]')).toHaveAttribute('aria-selected', 'true')
  await expect(page.locator('#server-account')).toHaveText('Conectado com um token pessoal')
  await expect(page.locator('#server-sign-out')).toBeVisible()
  await page.locator('#server-sign-in').click()
  await expect(page.locator('[data-view="first-run"]')).toBeVisible()
  await expect(page.locator('#first-run-back')).toBeVisible()
  await page.locator('#first-run-back').click()
  await expect(page.locator('[data-view="home"]')).toBeVisible()
})

test("Audio: microphone by name, system output and silence stop save immediately", async ({ open }) => {
  const page = await open()
  await page.locator('#open-settings').click()
  await page.locator('[data-tab="audio"]').click()
  await expect(page.locator('[data-panel="audio"]')).toBeVisible()
  await expect(page.locator('#microphone option')).toHaveText([
    'Padrão do sistema · Microfone embutido',
    'Microfone embutido',
    'Jabra Evolve2 65',
    'Nenhum',
  ])
  await expect(page.locator('#microphone')).toHaveValue('')
  await expect(page.locator('#audio-system option')).toHaveText([
    'Seguir a saída em uso',
    'Alto-falantes embutidos',
    'Jabra Evolve2 65',
    'Nenhum',
  ])
  await expect(page.locator('#audio-system')).toHaveValue('follow')
  await expect(page.locator('input[name="silence"][value="4"]')).toBeChecked()

  await page.locator('#microphone').selectOption('Jabra Evolve2 65')
  await expect.poll(async () => (await lastInput(page)).mic).toBe('Jabra Evolve2 65')

  await page.locator('#audio-system').selectOption('bluez_output.jabra')
  await expect.poll(async () => (await lastInput(page)).system_source).toBe('bluez_output.jabra')

  await page.locator('#silence .seg-opt', { hasText: 'Nunca' }).click()
  await expect(page.locator('input[name="silence"][value="0"]')).toBeChecked()
  expect((await lastInput(page)).note_silence_s).toBe(0)
  await page.locator('#silence .seg-opt', { hasText: '8 s' }).click()
  await expect.poll(async () => (await lastInput(page)).note_silence_s).toBe(8)

  await expect(page.locator('#language')).toHaveValue('')
  await expect(page.locator('#language option')).toHaveText([
    'Padrão da conta: Português',
    'Detectar automaticamente',
    'Português',
    'Español',
    'English',
  ])
  await page.locator('#language').selectOption('es')
  await expect.poll(async () => (await lastInput(page)).language).toBe('es')
  await expect(page.locator('#language')).toHaveValue('es')
  await page.locator('#language').selectOption('auto')
  await expect.poll(async () => (await lastInput(page)).language).toBe('auto')
  await page.locator('#language').selectOption('')
  await expect.poll(async () => (await lastInput(page)).language).toBe('')
})

test("Audio: None disables each source’s test, and both sources set to None are rejected", async ({ open }) => {
  const page = await open()
  await page.locator('#open-settings').click()
  await page.locator('[data-tab="audio"]').click()
  await expect(page.locator('#test-mic')).toBeEnabled()
  await expect(page.locator('#test-system')).toBeEnabled()

  await page.locator('#audio-system').selectOption('none')
  await expect.poll(async () => (await lastInput(page)).system_source).toBe('none')
  await expect(page.locator('#test-system')).toBeDisabled()
  await expect(page.locator('#test-mic')).toBeEnabled()

  await page.locator('#microphone').selectOption('none')
  await expect(page.locator('#config-notice')).toContainText('Escolha ao menos uma fonte de áudio')
  await expect(page.locator('#microphone')).toHaveValue('')

  await page.locator('#audio-system').selectOption('follow')
  await expect.poll(async () => (await lastInput(page)).system_source).toBe('follow')
  await page.locator('#microphone').selectOption('none')
  await expect.poll(async () => (await lastInput(page)).mic).toBe('none')
  await expect(page.locator('#test-mic')).toBeDisabled()
  await expect(page.locator('#test-system')).toBeEnabled()
})

test("Audio: microphone test shows the meter, changes to Stop and resets at the end", async ({ open }) => {
  const page = await open()
  await page.locator('#open-settings').click()
  await page.locator('[data-tab="audio"]').click()
  await expect(page.locator('#meter-test i')).toHaveCount(16)
  await page.locator('#test-mic').click()
  await expect(page.locator('#test-mic')).toHaveText('Parar')
  await expect(page.locator('#test-system')).toHaveText('Toque algo para testar')
  await expect(page.locator('#meter-test i:not([data-quiet])')).toHaveCount(6)
  await expect(page.locator('#test-mic')).toHaveText('Fale para testar')
  await expect(page.locator('#meter-test i[data-quiet]')).toHaveCount(16)
  expect((await calls(page)).filter((c) => c.command === 'source_test')).toEqual([
    { command: 'source_test', args: { source: 'mic' } },
  ])
})

test("Audio: Stop ends the system test early", async ({ open }) => {
  const page = await open()
  await page.locator('#open-settings').click()
  await page.locator('[data-tab="audio"]').click()
  await page.locator('#test-system').click()
  await expect(page.locator('#test-system')).toHaveText('Parar')
  await expect(page.locator('#meter-test i:not([data-quiet])')).toHaveCount(6)
  await page.locator('#test-system').click()
  await expect(page.locator('#test-system')).toHaveText('Toque algo para testar')
  await expect(page.locator('#meter-test i[data-quiet]')).toHaveCount(16)
  const tests = (await calls(page)).filter((c) => ['source_test', 'source_test_stop'].includes(c.command))
  expect(tests).toEqual([
    { command: 'source_test', args: { source: 'system' } },
    { command: 'source_test_stop', args: null },
  ])
})

test("Audio on Wayland without a portal: create and remove GNOME shortcuts", async ({ open }) => {
  const page = await open('wayland')
  await page.locator('#open-settings').click()
  await page.locator('[data-tab="audio"]').click()
  await expect(page.locator('#shortcuts-mode')).toHaveText(
    'Nesta sessão (Wayland), o eclume não ouve o teclado sozinho: crie os atalhos no GNOME.',
  )
  const rows = page.locator('#shortcuts .list-row')
  await expect(rows.locator('.list-row-sub')).toHaveText(Array(3).fill('Crie o atalho no sistema'))
  await expect(rows.locator('.shortcut-command')).toHaveCount(0)

  await page.locator('#shortcuts-gnome', { hasText: 'Criar atalhos no GNOME' }).click()
  await expect(page.locator('#config-notice')).toContainText('Atalhos criados no GNOME.')
  await expect(rows.locator('.list-row-sub')).toHaveText(Array(3).fill('Funciona com o eclume em segundo plano'))
  await expect(page.locator('#shortcuts-mode')).toHaveText('Nesta sessão (Wayland), os atalhos são do GNOME e chamam o eclume.')
  expect((await calls(page)).filter((c) => c.command === 'system_shortcuts')).toEqual([
    { command: 'system_shortcuts', args: { install: true } },
  ])

  await page.locator('#shortcuts-gnome', { hasText: 'Remover atalhos do GNOME' }).click()
  await expect(page.locator('#config-notice')).toContainText('Atalhos removidos do GNOME.')
  await expect(page.locator('#shortcuts-gnome')).toHaveText('Criar atalhos no GNOME')
})

test("Audio: shortcut registration status and replacement with the next combination", async ({ open }) => {
  const page = await open('shortcutInUse')
  await page.locator('#open-settings').click()
  await page.locator('[data-tab="audio"]').click()
  await expect(page.locator('#microphone')).toHaveValue('Headset antigo')
  await expect(page.locator('#microphone option:checked')).toHaveText('Headset antigo (desconectado)')

  await expect(page.locator('#shortcuts-mode')).toBeHidden()
  await expect(page.locator('#shortcuts-gnome')).toBeHidden()
  const rows = page.locator('#shortcuts .list-row')
  await expect(rows.locator('.list-row-title')).toHaveText(['Iniciar ou parar a gravação', 'Nova nota', 'Adicionar marcador'])
  await expect(rows.locator('kbd')).toHaveText(['Ctrl+Alt+R', 'Ctrl+Alt+N', 'Ctrl+Alt+M'])
  await expect(rows.nth(1).locator('.list-row-sub')).toHaveText('Em uso por outro app')
  await expect(rows.nth(1).locator('.list-row-sub')).toHaveAttribute('data-problem', '')

  const marker = page.locator('#shortcuts [data-shortcut="marker"]')
  await marker.getByRole('button', { name: 'Alterar' }).click()
  await expect(marker.locator('kbd')).toHaveText('Pressione a combinação…')
  await page.keyboard.press('Escape')
  await expect(page.locator('[data-view="settings"]')).toBeVisible()
  await expect(marker.locator('kbd')).toHaveText('Ctrl+Alt+M')

  await marker.getByRole('button', { name: 'Alterar' }).click()
  await page.keyboard.press('j')
  await expect(page.locator('#config-notice')).toContainText('Use Ctrl, Alt, Shift ou ⌘')
  await page.keyboard.press('Control+Alt+KeyJ')
  await expect(marker.locator('kbd')).toHaveText('Ctrl+Alt+J')
  const input = await lastInput(page)
  expect(input.shortcuts).toEqual({ record: 'Ctrl+Alt+R', note: 'Ctrl+Alt+N', marker: 'Ctrl+Alt+J' })
})

test("Sync: starts disabled, chooses a folder, enables and explains collections, Obsidian and agents", async ({ open }) => {
  const page = await open()
  await page.locator('#open-settings').click()
  await page.locator('[data-tab="folder"]').click()
  await expect(page.locator('[data-panel="folder"]')).toBeVisible()
  await expect(page.locator('#folder-enable')).not.toBeChecked()
  await expect(page.locator('#folder-transcripts')).toBeChecked()
  await expect(page.locator('#folder-path')).toHaveText('Nenhuma')
  await expect(page.locator('#folder-estado')).toHaveText('Desligada')
  await expect(page.locator('#folder-now')).toBeDisabled()

  // The text explains what goes into the folder and how Obsidian and agents can use it.
  const como = page.locator('#folder-layout')
  await expect(como).toContainText('Coleções viram subpastas, e cada uma se divide por mês')
  await expect(como).toContainText('2026-09-18_1100_01928f3a.md')
  await expect(como).toContainText('O título fica dentro do arquivo')
  await expect(como).toContainText('sem-colecao')
  await expect(como).toContainText('Vault do Obsidian')
  await expect(como).toContainText('AGENTS.md')
  await expect(como).toContainText('É um espelho')

  // Enabling without a folder is rejected and the switch resets.
  await page.locator('label.switch', { hasText: 'Sincronizar resumos numa pasta' }).click()
  await expect(page.locator('#config-notice.alert-error')).toContainText('Escolha a pasta dos resumos')
  await expect(page.locator('#folder-enable')).not.toBeChecked()

  await page.locator('#folder-choose').click()
  await expect(page.locator('#folder-path')).toHaveText('/home/ana/Obsidian/eclume')
  expect((await lastInput(page)).mirror_dir).toBe('/home/ana/Obsidian/eclume')
  await expect(page.locator('#folder-estado')).toHaveText('Desligada')

  await page.locator('label.switch', { hasText: 'Sincronizar resumos numa pasta' }).click()
  await expect(page.locator('#folder-enable')).toBeChecked()
  expect((await lastInput(page)).mirror_enabled).toBe(true)
  await expect(page.locator('#folder-estado')).toHaveText('Aguardando o primeiro ciclo')
  await expect(page.locator('#folder-now')).toBeEnabled()

  await page.locator('label.switch', { hasText: 'Incluir as transcrições' }).click()
  await expect(page.locator('#folder-transcripts')).not.toBeChecked()
  expect((await lastInput(page)).mirror_transcripts).toBe(false)
})

test("Sync: Sync now requests a cycle and displays its result; help opens the article", async ({ open }) => {
  const page = await open()
  await page.locator('#open-settings').click()
  await page.locator('[data-tab="folder"]').click()
  await page.locator('#folder-choose').click()
  await page.locator('label.switch', { hasText: 'Sincronizar resumos numa pasta' }).click()
  await page.locator('#folder-now').click()
  await expect(page.locator('#folder-estado')).toContainText('12 gravações lidas no último ciclo')
  await expect(page.locator('#folder-estado')).toHaveAttribute('data-status', 'synced')
  await page.locator('#folder-help').click()
  const made = (await calls(page)).filter((c) => c.command === 'mirror_sync_now' || c.command === 'open_help')
  expect(made).toEqual([
    { command: 'mirror_sync_now', args: null },
    { command: 'open_help', args: { article: 'synced-folder' } },
  ])
})

test("General: language changes immediately and Automatic restores the resolved locale", async ({ open }) => {
  const page = await open()
  await page.locator('#open-settings').click()
  const automatic = page.locator('input[name="locale"][value=""]')
  const english = page.locator('input[name="locale"][value="en"]')
  await expect(automatic).toBeChecked()
  // A document marker survives locale changes, proving the window was not reloaded.
  await page.evaluate(() => { document.documentElement.dataset.localeTest = 'same-document' })
  await page.locator('#locale .seg-opt', { has: english }).click()
  await expect(english).toBeChecked()
  await expect(page.locator('[role="tab"]')).toHaveText(['General', 'Meetings', 'Audio', 'Dictation', 'Storage', 'Folder', 'Integrations', 'Server'])
  expect((await calls(page)).filter((c) => c.command === 'set_locale')).toEqual([
    { command: 'set_locale', args: { choice: 'en' } },
  ])
  await expect(page.locator('html')).toHaveAttribute('lang', 'en')
  await expect(page.locator('html')).toHaveAttribute('data-locale-test', 'same-document')

  // Entering Settings again reflects the persisted explicit choice.
  await page.locator('#config-back').click()
  await page.locator('#open-settings').click()
  await expect(english).toBeChecked()
  await page.locator('#locale .seg-opt', { has: automatic }).click()
  await expect(automatic).toBeChecked()
  await expect(page.locator('[role="tab"]')).toHaveText(['Geral', 'Reuniões', 'Áudio', 'Ditado', 'Armazenamento', 'Pasta', 'Integrações', 'Servidor'])
  await expect(page.locator('html')).toHaveAttribute('lang', 'pt-BR')
  await expect(page.locator('html')).toHaveAttribute('data-locale-test', 'same-document')
  expect((await calls(page)).filter((c) => c.command === 'set_locale')).toEqual([
    { command: 'set_locale', args: { choice: 'en' } },
    { command: 'set_locale', args: { choice: null } },
  ])
})

test("Audio: shortcut labels and registration codes follow locale changes while unknown problems pass through", async ({ open }) => {
  const page = await open('shortcutInUse')
  await page.locator('#open-settings').click()
  await page.locator('#locale .seg-opt', { hasText: 'English' }).click()
  await page.locator('[data-tab="audio"]').click()
  const rows = page.locator('#shortcuts .list-row')
  await expect(rows.locator('.list-row-title')).toHaveText(['Start or stop recording', 'New note', 'Add marker'])
  await expect(rows.nth(1).locator('.list-row-sub')).toHaveText('In use by another app')

  // Simulate a resolved locale update while Audio is open.
  await page.evaluate(() => {
    const mock = (window as unknown as { __mock: {
      state: { status: { locale: string; locale_choice: string | null } }
      emit: (event: string) => void
    } }).__mock
    mock.state.status.locale = 'pt-BR'
    mock.state.status.locale_choice = 'pt-BR'
    mock.emit('status-changed')
  })
  await expect(rows.locator('.list-row-title')).toHaveText(['Iniciar ou parar a gravação', 'Nova nota', 'Adicionar marcador'])
  await expect(rows.nth(1).locator('.list-row-sub')).toHaveText('Em uso por outro app')
  await page.locator('[data-tab="general"]').click()
  await expect(page.locator('input[name="locale"][value="pt-BR"]')).toBeChecked()

  // A choice update with the same resolved locale must also refresh the radio group.
  await page.evaluate(() => {
    const mock = (window as unknown as { __mock: {
      state: {
        status: { locale_choice: string | null }
        settings: { shortcuts: { registration: string; problem: string }[] }
      }
      emit: (event: string) => void
    } }).__mock
    mock.state.status.locale_choice = null
    Object.assign(mock.state.settings.shortcuts[1], { registration: 'future_code', problem: 'Backend detail' })
    mock.emit('status-changed')
  })
  await expect(page.locator('input[name="locale"][value=""]')).toBeChecked()
  await page.locator('#config-back').click()
  await page.locator('#open-settings').click()
  await page.locator('[data-tab="audio"]').click()
  await expect(rows.nth(1).locator('.list-row-sub')).toHaveText('Backend detail')
})

test("Dictation tab shows the one shortcut and saves the paste key, history size and switches", async ({ open }) => {
  const page = await open()
  await page.keyboard.press('Control+,')
  await page.locator('[data-tab="dictation"]').click()
  await expect(page.locator('#dictation-enabled')).toBeChecked()
  await expect(page.locator('#dictation-shortcuts .list-row')).toHaveCount(1)
  await expect(page.locator('#dictation-shortcuts .list-row-title')).toHaveText('Ditar')
  await expect(page.locator('[data-panel="dictation"]')).not.toContainText(/modelo de texto|template|slot|do 2 ao 9/i)
  await expect(page.locator('#dictation-paste-key')).toHaveValue('shift-insert')
  await page.locator('#dictation-paste-key').selectOption('ctrl-shift-v')
  await expect.poll(async () => (await lastInput(page)).dictation).toEqual({ paste_key: 'ctrl-shift-v' })
  await page.locator('#dictation-history-size').fill('5')
  await page.locator('#dictation-history-size').press('Tab')
  await expect.poll(async () => (await lastInput(page)).dictation).toEqual({ history_size: 5 })
  await page.locator('label.switch', { has: page.locator('#dictation-enabled') }).click()
  await expect.poll(async () => (await lastInput(page)).dictation).toEqual({ enabled: false })
  await expect(page.locator('#dictation-restore')).toBeChecked()
  await page.locator('label.switch', { has: page.locator('#dictation-restore') }).click()
  await expect.poll(async () => (await lastInput(page)).dictation).toEqual({ restore_clipboard: false })
  await expect(page.locator('#dictation-notify')).toBeChecked()
  await page.locator('label.switch', { has: page.locator('#dictation-notify') }).click()
  await expect.poll(async () => (await lastInput(page)).dictation).toEqual({ notify_ready: false })
  await expect(page.locator('#dictation-indicator')).toBeChecked()
  await page.locator('label.switch', { has: page.locator('#dictation-indicator') }).click()
  await expect.poll(async () => (await lastInput(page)).dictation).toEqual({ indicator: false })
  await expect(page.locator('#dictation-sounds')).toBeChecked()
  await expect(page.locator('#dictation-sound-volume')).toHaveValue('low')
  await page.locator('#dictation-sound-volume').selectOption('high')
  await expect.poll(async () => (await lastInput(page)).dictation).toEqual({ sound_volume: 'high' })
  await page.locator('label.switch', { has: page.locator('#dictation-sounds') }).click()
  await expect.poll(async () => (await lastInput(page)).dictation).toEqual({ sounds: false })
  await expect(page.locator('#dictation-sound-volume')).toBeDisabled()
})

test("Dictation tab captures a new combination", async ({ open }) => {
  const page = await open()
  await page.keyboard.press('Control+,')
  await page.locator('[data-tab="dictation"]').click()
  await page.locator('[data-shortcut="dictate-raw"] button').click()
  await page.keyboard.press('Control+Alt+KeyJ')
  await expect(page.locator('[data-shortcut="dictate-raw"] kbd')).toHaveText('Ctrl+Alt+J')
  expect((await lastInput(page)).dictation).toEqual({ shortcuts: { 'dictate-raw': 'Ctrl+Alt+J' } })
})
