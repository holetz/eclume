import type { Page } from '@playwright/test'
import { test, expect, calls } from './fixtures'

type Mock = {
  __mock: { state: { updateAnswer: unknown }; emit: (event: string, payload: unknown) => void }
}

const box = (page: Page) => page.locator('#update-result')

async function answerWith(page: Page, answer: Record<string, unknown>) {
  await page.evaluate((value) => {
    ;(window as unknown as Mock).__mock.state.updateAnswer = value
  }, answer)
}

async function publish(page: Page, state: Record<string, unknown>) {
  await page.evaluate((value) => {
    ;(window as unknown as Mock).__mock.emit('update-changed', value)
  }, state)
}

async function askFromHelp(page: Page) {
  await page.locator('#open-help').click()
  await page.locator('#help-updates').click()
}

const commands = async (page: Page) =>
  (await calls(page)).map((c) => c.command).filter((c) => c.endsWith('_update'))

test('the help menu opens General and checks', async ({ open }) => {
  const page = await open()
  await askFromHelp(page)
  await expect(page.locator('[data-panel="general"]')).toBeVisible()
  await expect(box(page)).toContainText('O eclume está atualizado')
  await expect(box(page)).toContainText('A versão 0.2.0')
  await expect(page.locator('#update-version')).toHaveText('eclume 0.2.0')
  await expect(page.locator('#update-install')).toBeHidden()
  expect(await commands(page)).toEqual(['check_update'])
})

test('opening Settings checks nothing', async ({ open }) => {
  const page = await open()
  await page.locator('#open-settings').click()
  await expect(page.locator('#update-check')).toBeVisible()
  await expect(box(page)).toBeHidden()
  expect(await commands(page)).toEqual([])
})

test('an available version shows its notes and installs at a click', async ({ open }) => {
  const page = await open()
  await page.locator('#open-settings').click()
  await answerWith(page, { state: 'available', version: '0.3.0', notes: 'Ditado mais rápido' })
  await page.locator('#update-check').click()
  await expect(box(page)).toContainText('A versão 0.3.0 está disponível')
  await expect(box(page)).toContainText('Ditado mais rápido')
  expect(await commands(page)).toEqual(['check_update'])
  await page.locator('#update-install').click()
  await expect(box(page)).toContainText('Instalando a versão 0.3.0')
  await expect(box(page)).toContainText('senha de administrador')
  await expect(page.locator('#update-check')).toBeDisabled()
  await expect(page.locator('#update-install')).toBeHidden()
})

const STATES: [string, Record<string, unknown>, string[]][] = [
  ['checking', { state: 'checking' }, ['Verificando atualizações']],
  ['downloading', { state: 'downloading', version: '0.3.0' }, ['Baixando a versão 0.3.0']],
  ['waiting for a recording', { state: 'waiting', version: '0.3.0', busy: 'recording' }, ['aguardando', 'gravação em andamento']],
  ['waiting for an upload', { state: 'waiting', version: '0.3.0', busy: 'syncing' }, ['envio em andamento']],
  ['waiting for a dictation', { state: 'waiting', version: '0.3.0', busy: 'dictating' }, ['ditado em andamento']],
  ['installed and restarting', { state: 'installed', version: '0.3.0', busy: null }, ['foi instalada', 'Reiniciando']],
  ['installed, restart pending', { state: 'installed', version: '0.3.0', busy: 'recording' }, ['reinicia quando']],
  ['no server', { state: 'failed', reason: 'noServer', detail: '' }, ['Nenhum servidor configurado']],
  ['unreachable', { state: 'failed', reason: 'unreachable', detail: 'tempo esgotado' }, ['fora de alcance', 'tempo esgotado']],
  ['pinned CA', { state: 'failed', reason: 'ca', detail: '' }, ['autoridade certificadora']],
  ['no manifest', { state: 'failed', reason: 'manifest', detail: '' }, ['informações de atualização']],
  ['download', { state: 'failed', reason: 'download', detail: '' }, ['O download falhou']],
  ['install', { state: 'failed', reason: 'install', detail: '' }, ['A instalação falhou']],
  ['development', { state: 'failed', reason: 'development', detail: '' }, ['não se atualiza']],
]

for (const [name, state, texts] of STATES) {
  test(`a published state is answered: ${name}`, async ({ open }) => {
    const page = await open()
    await page.locator('#open-settings').click()
    await publish(page, state)
    for (const text of texts) await expect(box(page)).toContainText(text)
  })
}

test('a refused password is its own answer and the version stays installable', async ({ open }) => {
  const page = await open()
  await page.locator('#open-settings').click()
  await publish(page, { state: 'refused', version: '0.3.0' })
  await expect(box(page)).toContainText('A versão 0.3.0 não foi instalada')
  await expect(box(page)).toContainText('senha de administrador foi recusada')
  await expect(page.locator('#update-install')).toBeVisible()
})

for (const viewport of [{ width: 520, height: 600 }, { width: 380, height: 420 }]) {
  test(`the answer fits ${viewport.width} x ${viewport.height}`, async ({ open }) => {
    const page = await open()
    await page.setViewportSize(viewport)
    await answerWith(page, { state: 'available', version: '0.3.0', notes: 'n'.repeat(200) })
    await askFromHelp(page)
    await expect(page.locator('#update-install')).toBeInViewport()
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
    expect(overflow).toBeLessThanOrEqual(0)
  })
}

test('an outcome published before the answer is not overwritten', async ({ open }) => {
  const page = await open()
  await page.locator('#open-settings').click()
  await page.evaluate(() => {
    const state = (window as unknown as { __mock: { state: { overtaken: boolean } } }).__mock.state
    state.overtaken = true
  })
  await page.locator('#update-check').click()
  await expect(box(page)).toContainText('O eclume está atualizado')
})
