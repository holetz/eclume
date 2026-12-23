import { test, expect, calls } from './fixtures'
import type { Page } from '@playwright/test'

const MAX_MS = 300000
const idle = { phase: 'idle', slot: null, hold: false, stage: null, listening_since_ms: null, max_ms: MAX_MS, template: null }
const recording = { phase: 'recording', slot: 2, hold: true, listening_since_ms: null, max_ms: MAX_MS, template: 'E-mail' }

async function openIndicator(page: Page) {
  await page.goto('http://eclume.test/dictation-indicator.html')
  await expect(page.locator('#indicator-meter .dictation-indicator-bar')).toHaveCount(12)
}

/** Opens the indicator with the page's clock stopped: only `runFor` moves it, however slow the machine is. */
async function openIndicatorWithStoppedClock(page: Page) {
  const now = Date.now()
  await page.clock.install({ time: now - 60_000 })
  await openIndicator(page)
  await page.clock.pauseAt(now)
}

const emit = (page: Page, event: string, payload: unknown) =>
  page.evaluate(([name, body]) => (window as any).__mock.emit(name, body), [event, payload] as const)

const outcome = (kind: string, extra: object = {}) => ({
  kind,
  max_duration: false,
  rewrite_failed: false,
  paste_key: null,
  message: null,
  retry: false,
  ...extra,
})

const hides = async (page: Page) => (await calls(page)).filter((c) => c.command === 'dictation_indicator_hide').length

test('the indicator carries the title the GNOME extension anchors to', async ({ open }) => {
  const page = await open()
  await openIndicator(page)
  await expect(page).toHaveTitle('eclume · ditado · indicador')
})

test('the indicator follows the stages from the microphone to the paste', async ({ open }) => {
  const page = await open()
  await openIndicator(page)
  const root = page.locator('#indicator')
  await emit(page, 'dictation-changed', { ...recording, stage: 'opening' })
  await expect(root).toHaveAttribute('data-state', 'opening')
  await expect(page.locator('#indicator-text')).toContainText(/Abrindo o microfone|Opening the microphone/)
  await emit(page, 'dictation-changed', { ...recording, stage: 'listening', listening_since_ms: Date.now() - 65000 })
  await expect(root).toHaveAttribute('data-state', 'listening')
  await expect(page.locator('#indicator-timer')).toHaveText(/^1:0[5-6]$/)
  await emit(page, 'dictation-level', 0.5)
  await expect(page.locator('#indicator-sub')).toHaveText('E-mail')
  await expect(page.locator('.dictation-indicator-bar[data-lit]')).toHaveCount(6)
  await emit(page, 'dictation-level', 1)
  await expect(page.locator('.dictation-indicator-bar[data-lit]')).toHaveCount(12)
  await emit(page, 'dictation-changed', { ...recording, phase: 'working', stage: 'transcribing' })
  await expect(root).toHaveAttribute('data-state', 'transcribing')
  await expect(page.locator('#indicator-timer')).toHaveText('')
  await emit(page, 'dictation-changed', { ...recording, phase: 'working', stage: 'loading_model' })
  await expect(root).toHaveAttribute('data-state', 'loading_model')
  await expect(page.locator('#indicator-text')).toHaveText(/^(Carregando o modelo|Loading the model)…$/)
  await expect(page.locator('#indicator-cancel')).toBeVisible()
  await emit(page, 'dictation-changed', { ...recording, phase: 'working', stage: 'rewriting' })
  await expect(page.locator('#indicator-text')).toContainText(/Aplicando «E-mail»|Applying “E-mail”/)
  await emit(page, 'dictation-changed', { ...recording, phase: 'working', stage: 'pasting' })
  await expect(root).toHaveAttribute('data-state', 'pasting')
  await expect(page.locator('#indicator-cancel')).toBeVisible()
})

test('the last seconds count down and a quiet microphone is hinted', async ({ open }) => {
  const page = await open()
  await openIndicator(page)
  const root = page.locator('#indicator')
  await emit(page, 'dictation-changed', { ...recording, stage: 'listening', listening_since_ms: Date.now() - (MAX_MS - 10000) })
  await expect(root).toHaveAttribute('data-countdown', '')
  await expect(page.locator('#indicator-timer')).toHaveText(/^0:(09|10)$/)
  // More than 3 s since the listening started with no level over the threshold.
  await expect(root).toHaveAttribute('data-silent', '')
  await expect(page.locator('#indicator-sub')).toContainText(/microfone|microphone/)
  await emit(page, 'dictation-level', 0.4)
  await expect(root).not.toHaveAttribute('data-silent', '')
  await expect(page.locator('#indicator-sub')).toHaveText('E-mail')
})

test('a fresh listening is neither silent nor counting down', async ({ open }) => {
  const page = await open()
  await openIndicator(page)
  const root = page.locator('#indicator')
  await emit(page, 'dictation-changed', { ...recording, stage: 'listening', listening_since_ms: Date.now() })
  await expect(root).toHaveAttribute('data-state', 'listening')
  await expect(root).not.toHaveAttribute('data-countdown', '')
  await expect(root).not.toHaveAttribute('data-silent', '')
  await expect(page.locator('#indicator-timer')).toHaveText('0:00')
})

test('the ✕ cancels the dictation without hiding before the result', async ({ open }) => {
  const page = await open()
  await openIndicator(page)
  await emit(page, 'dictation-changed', { ...recording, stage: 'listening', listening_since_ms: Date.now() })
  await page.locator('#indicator-cancel').click()
  expect((await calls(page)).some((c) => c.command === 'dictation_cancel')).toBe(true)
  expect(await hides(page)).toBe(0)
  await emit(page, 'dictation-outcome', outcome('cancelled'))
  await expect.poll(() => hides(page)).toBe(1)
})

test('each result is shown and the indicator hides after its linger', async ({ open }) => {
  const page = await open()
  await openIndicatorWithStoppedClock(page)
  const root = page.locator('#indicator')
  const cases: [string, object, string, RegExp, number][] = [
    ['pasted', {}, 'pasted', /Colado|Pasted/, 1500],
    ['pasted', { rewrite_failed: true }, 'rewrite_failed', /Colado|Pasted/, 3000],
    ['copied', { paste_key: 'Ctrl+V' }, 'copied', /Ctrl\+V/, 5000],
    ['no_speech', {}, 'no_speech', /Nenhuma fala|No speech/, 3000],
    ['failed', { message: 'the server is offline' }, 'failed', /falhou|failed/, 6000],
  ]
  let expected = 0
  for (const [kind, extra, state, text, linger] of cases) {
    await emit(page, 'dictation-changed', { ...recording, stage: 'listening', listening_since_ms: Date.now() })
    await expect(root).toHaveAttribute('data-state', 'listening')
    await emit(page, 'dictation-outcome', outcome(kind, extra))
    await emit(page, 'dictation-changed', idle)
    await expect(root).toHaveAttribute('data-state', state)
    await expect(page.locator('#indicator-text')).toHaveText(text)
    await expect(page.locator('#indicator-cancel')).toBeHidden()
    await page.clock.runFor(linger - 100)
    expect(await hides(page)).toBe(expected)
    await page.clock.runFor(200)
    expected += 1
    await expect.poll(() => hides(page)).toBe(expected)
  }
  await expect(page.locator('#indicator-sub')).toHaveText('the server is offline')
})

test('a new dictation during the linger keeps the indicator', async ({ open }) => {
  const page = await open()
  await openIndicatorWithStoppedClock(page)
  await emit(page, 'dictation-outcome', outcome('copied'))
  await emit(page, 'dictation-changed', idle)
  await expect(page.locator('#indicator')).toHaveAttribute('data-state', 'copied')
  await emit(page, 'dictation-changed', { ...recording, stage: 'opening' })
  await expect(page.locator('#indicator')).toHaveAttribute('data-state', 'opening')
  await page.clock.runFor(6000)
  expect(await hides(page)).toBe(0)
})

const retries = async (page: Page) => (await calls(page)).filter((c) => c.command === 'dictation_retry').length

test('a failure that kept its clip offers "Tentar de novo" and sends it again', async ({ open }) => {
  const page = await open()
  await openIndicatorWithStoppedClock(page)
  const action = page.locator('#indicator-action')
  await emit(page, 'dictation-changed', { ...recording, stage: 'listening', listening_since_ms: Date.now() })
  await expect(action).toBeHidden()
  await emit(page, 'dictation-outcome', outcome('failed', { message: 'the server is offline', retry: true }))
  await emit(page, 'dictation-changed', idle)
  await expect(page.locator('#indicator')).toHaveAttribute('data-state', 'failed')
  await expect(action).toBeVisible()
  await expect(action).toHaveText(/Tentar de novo|Try again/)
  await action.click()
  expect(await retries(page)).toBe(1)
  expect(await hides(page)).toBe(0)
  await expect(action).toBeHidden()
  // The session answers with the retry's own status: the failure goes away.
  await emit(page, 'dictation-changed', { ...recording, phase: 'working', stage: 'transcribing' })
  await expect(page.locator('#indicator')).toHaveAttribute('data-state', 'transcribing')
  await page.clock.runFor(7000)
  expect(await hides(page)).toBe(0)
})

test('a failure without a kept clip has no retry button', async ({ open }) => {
  const page = await open()
  await openIndicator(page)
  await emit(page, 'dictation-outcome', outcome('failed', { message: 'sem rede' }))
  await emit(page, 'dictation-changed', idle)
  await expect(page.locator('#indicator')).toHaveAttribute('data-state', 'failed')
  await expect(page.locator('#indicator-action')).toBeHidden()
})

test('a cancel that kept its clip offers "Desfazer" for about 5 s', async ({ open }) => {
  const page = await open()
  await openIndicatorWithStoppedClock(page)
  await emit(page, 'dictation-changed', { ...recording, stage: 'listening', listening_since_ms: Date.now() })
  await emit(page, 'dictation-outcome', outcome('cancelled', { retry: true }))
  await emit(page, 'dictation-changed', idle)
  const action = page.locator('#indicator-action')
  await expect(page.locator('#indicator')).toHaveAttribute('data-state', 'cancelled')
  await expect(page.locator('#indicator-text')).toHaveText(/Cancelado|Cancelled/)
  await expect(action).toHaveText(/Desfazer|Undo/)
  await page.clock.runFor(4900)
  expect(await hides(page)).toBe(0)
  await action.click()
  expect(await retries(page)).toBe(1)
  await page.clock.runFor(200)
  await expect.poll(() => hides(page)).toBe(1)
})

test('a cancel that kept nothing hides at once and offers nothing', async ({ open }) => {
  const page = await open()
  await openIndicator(page)
  await emit(page, 'dictation-outcome', outcome('cancelled'))
  await expect.poll(() => hides(page)).toBe(1)
  await expect(page.locator('#indicator-action')).toBeHidden()
})

test('the retry button fits the 320 × 64 window without scrolling', async ({ open }) => {
  const page = await open()
  await page.setViewportSize({ width: 320, height: 64 })
  await openIndicator(page)
  await emit(page, 'dictation-outcome', outcome('failed', { message: 'a long message about the server being offline', retry: true }))
  await emit(page, 'dictation-changed', idle)
  await expect(page.locator('#indicator-action')).toBeVisible()
  const fits = await page.evaluate(() => {
    const root = document.documentElement
    return root.scrollWidth <= root.clientWidth && root.scrollHeight <= root.clientHeight
  })
  expect(fits).toBe(true)
})
