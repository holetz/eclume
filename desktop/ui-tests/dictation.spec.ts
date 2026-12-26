import { test, expect, calls } from './fixtures'

async function openWindow(page: import('@playwright/test').Page) {
  await page.goto('http://eclume.test/dictation.html')
}

test("the window lists the history, copies and pastes an entry", async ({ open }) => {
  const page = await open()
  await openWindow(page)
  await expect(page.locator('#dictation-history .dictation-entry')).toHaveCount(2)
  await expect(page.locator('[data-entry="2"] .dictation-text')).toHaveText('Oi, tudo bem?')
  await expect(page.locator('[data-entry="1"] .dictation-text')).toHaveText('lembrar de ligar')
  await page.locator('[data-entry="1"] [data-role="copy"]').click()
  await page.locator('[data-entry="1"] [data-role="paste"]').click()
  const log = await calls(page)
  expect(log.filter((c) => c.command === 'dictation_copy')[0].args).toEqual({ text: 'lembrar de ligar' })
  expect(log.filter((c) => c.command === 'dictation_paste')[0].args).toEqual({ text: 'lembrar de ligar' })
})

test("an entry's text takes the window width in the body font, above its actions", async ({ open }) => {
  const page = await open()
  await page.setViewportSize({ width: 420, height: 520 })
  await openWindow(page)
  const text = page.locator('[data-entry="2"] .dictation-text')
  const box = await text.boundingBox()
  expect(box!.width).toBeGreaterThan(420 / 2)
  const weight = await text.evaluate((node) => Number(getComputedStyle(node).fontWeight))
  expect(weight).toBeLessThan(600)
  const actions = await page.locator('[data-entry="2"] [data-role="copy"]').boundingBox()
  expect(actions!.y).toBeGreaterThan(box!.y + box!.height - 1)
})

test("the window shows the session state and cancels a capture", async ({ open }) => {
  const page = await open()
  await openWindow(page)
  await expect(page.locator('#dictation-state')).toHaveAttribute('data-phase', 'idle')
  await expect(page.locator('#dictation-cancel')).toBeHidden()
  await page.evaluate(() => (window as any).__mock.emit('dictation-changed', { phase: 'recording', hold: true }))
  await expect(page.locator('#dictation-state')).toHaveAttribute('data-phase', 'recording')
  await expect(page.locator('#dictation-cancel')).toBeVisible()
  await page.keyboard.press('Escape')
  expect((await calls(page)).some((c) => c.command === 'dictation_cancel')).toBe(true)
  await page.evaluate(() => (window as any).__mock.emit('dictation-changed', { phase: 'idle', hold: false }))
  await expect(page.locator('#dictation-cancel')).toBeHidden()
})

test("the window has no template, and an entry a template rewrote keeps its text", async ({ open }) => {
  const page = await open()
  await openWindow(page)
  await expect(page.locator('[data-entry="2"] .dictation-text')).toHaveText('Oi, tudo bem?')
  await expect(page.locator('select, form')).toHaveCount(0)
  await expect(page.locator('main')).not.toContainText(/modelo|template|Mensagem|slot/i)
  expect((await calls(page)).map((c) => c.command).filter((command) => /template|apply/.test(command))).toEqual([])
})

test("clearing empties the history", async ({ open }) => {
  const page = await open()
  await openWindow(page)
  await page.locator('#dictation-clear').click()
  await expect(page.locator('#dictation-history .dictation-entry')).toHaveCount(0)
  await expect(page.locator('#dictation-empty')).toBeVisible()
})

test("the window names the stage and keeps Cancel visible while working", async ({ open }) => {
  const page = await open()
  await openWindow(page)
  const state = page.locator('#dictation-state')
  const emit = (payload: object) =>
    page.evaluate((status) => (window as any).__mock.emit('dictation-changed', status), payload)
  const base = { phase: 'recording', hold: true, listening_since_ms: null, max_ms: 300000 }
  await emit({ ...base, stage: 'opening' })
  await expect(state).toHaveAttribute('data-stage', 'opening')
  await expect(state).toContainText(/Abrindo o microfone|Opening the microphone/)
  await emit({ ...base, stage: 'listening', listening_since_ms: Date.now() })
  await expect(state).toHaveAttribute('data-stage', 'listening')
  await emit({ ...base, phase: 'working', stage: 'transcribing' })
  await expect(state).toHaveAttribute('data-stage', 'transcribing')
  await expect(state).toContainText(/Transcrevendo|Transcribing/)
  await expect(page.locator('#dictation-cancel')).toBeVisible()
  await emit({ ...base, phase: 'working', stage: 'loading_model' })
  await expect(state).toHaveText(/^(Carregando o modelo|Loading the model)…$/)
  await expect(page.locator('#dictation-cancel')).toBeVisible()
  await page.locator('#dictation-cancel').click()
  expect((await calls(page)).some((c) => c.command === 'dictation_cancel')).toBe(true)
  await emit({ ...base, phase: 'working', stage: 'pasting' })
  await expect(state).toContainText(/Colando|Pasting/)
  await emit({ phase: 'idle', hold: false, stage: null, listening_since_ms: null, max_ms: 300000 })
  await expect(page.locator('#dictation-cancel')).toBeHidden()
})
