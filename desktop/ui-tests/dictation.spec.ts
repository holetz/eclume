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
  await page.evaluate(() => (window as any).__mock.emit('dictation-changed', { phase: 'recording', slot: 2, hold: true }))
  await expect(page.locator('#dictation-state')).toHaveAttribute('data-phase', 'recording')
  await expect(page.locator('#dictation-cancel')).toBeVisible()
  await page.keyboard.press('Escape')
  expect((await calls(page)).some((c) => c.command === 'dictation_cancel')).toBe(true)
  await page.evaluate(() => (window as any).__mock.emit('dictation-changed', { phase: 'idle', slot: null, hold: false }))
  await expect(page.locator('#dictation-cancel')).toBeHidden()
})

test("applying another template rewrites the entry from the raw text", async ({ open }) => {
  const page = await open()
  await openWindow(page)
  await page.locator('[data-entry="1"] select').selectOption('t2')
  await expect(page.locator('[data-entry="1"] .dictation-text')).toHaveText('[E-mail] lembrar de ligar')
})

test("templates are created and deleted, and clearing empties the history", async ({ open }) => {
  const page = await open()
  await openWindow(page)
  await expect(page.locator('#dictation-templates .list-row')).toHaveCount(2)
  await page.locator('#template-new').click()
  await page.locator('#template-name').fill('Ata')
  await page.locator('#template-instruction').fill('Reescreva como ata')
  await page.locator('#template-slot').selectOption('3')
  await page.locator('#template-form button[type="submit"]').click()
  await expect(page.locator('#dictation-templates .list-row')).toHaveCount(3)
  await page.locator('[data-template="t2"] [data-role="delete"]').click()
  await expect(page.locator('#dictation-templates .list-row')).toHaveCount(2)
  await page.locator('#dictation-clear').click()
  await expect(page.locator('#dictation-history .dictation-entry')).toHaveCount(0)
  await expect(page.locator('#dictation-empty')).toBeVisible()
})
