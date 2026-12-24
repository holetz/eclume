// Visual checks: each view at both window sizes (520 × 600, the default, and 380 × 420, the
// smallest useful size) and both themes. Check app fonts, no external requests, no
// horizontal scrolling, square DS corners and the record button in --color-rec; save screenshots
// under captures/<view>-<size>-<theme>.png for review.
import { mkdir } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import type { Page } from '@playwright/test'
import { test, expect } from './fixtures'

const SCREENSHOTS = path.join(path.dirname(fileURLToPath(import.meta.url)), 'captures')

const SIZES = [
  { name: '520x600', width: 520, height: 600 },
  { name: '380x420', width: 380, height: 420 },
]

const THEMES = [
  { name: 'light', scheme: 'light' },
  { name: 'dark', scheme: 'dark' },
] as const

type View = { name: string; scenario: string; ready: string; go?: (page: Page) => Promise<void> }

const tab = (name) => async (page: Page) => {
  await page.keyboard.press('Control+,')
  await page.locator(`[data-tab="${name}"]`).click()
}

const VIEWS = [
  { name: 'home', scenario: 'queue', ready: '#queue li' },
  { name: 'recording', scenario: 'markers', ready: '#count-markers' },
  { name: 'note', scenario: 'note', ready: '#note-silence' },
  { name: 'updated', scenario: 'updated', ready: '#updated' },
  { name: 'first-run', scenario: 'firstRun', ready: '#first-run-servers .choice' },
  {
    name: 'first-run-check',
    scenario: 'firstRun',
    ready: '#first-run-trust',
    go: async (page) => page.locator('#first-run-servers .choice').nth(1).click(),
  },
  {
    name: 'import',
    scenario: 'idle',
    ready: '#import-file',
    go: async (page) => {
      await page.keyboard.press('Control+o')
      await page.locator('#import-choose').click()
    },
  },
  { name: 'settings-general', scenario: 'idle', ready: '#theme .seg-opt', go: tab('general') },
  { name: 'settings-meetings', scenario: 'idle', ready: '#apps .list-row', go: tab('meetings') },
  { name: 'settings-audio', scenario: 'idle', ready: '#shortcuts .list-row', go: tab('audio') },
  { name: 'settings-storage', scenario: 'idle', ready: '#space-used:not(:empty)', go: tab('storage') },
  { name: 'settings-folder', scenario: 'idle', ready: '#folder-rules li', go: tab('folder') },
  { name: 'settings-integrations', scenario: 'idle', ready: '#integrations > li', go: tab('integrations') },
  {
    name: 'settings-integrations-confirm',
    scenario: 'idle',
    ready: '.integration-confirm',
    go: async (page) => {
      await tab('integrations')(page)
      await page.locator('[data-key="browser_extension:primary"]').click()
    },
  },
  { name: 'settings-server', scenario: 'idle', ready: '#server-account:not(:empty)', go: tab('server') },
  {
    name: 'shortcuts',
    scenario: 'idle',
    ready: '#shortcuts-global dt',
    go: async (page) => page.keyboard.press('Control+/'),
  },
  {
    name: 'help-menu',
    scenario: 'idle',
    ready: '#menu-help:not([hidden])',
    go: async (page) => page.locator('#open-help').click(),
  },
]

/** Selectors for DS components that must have square corners (--radius-* tokens are 0). */
const SQUARE = '.btn, .input, .alert, .choice, .badge, .code-block, .seg, .seg-opt, .tab, .menu, .list, .dropzone, .queue li'

for (const view of VIEWS) {
  for (const size of SIZES) {
    for (const theme of THEMES) {
      test(`${view.name} · ${size.name} · ${theme.name}`, async ({ open, externalRequests, page }) => {
        await page.setViewportSize({ width: size.width, height: size.height })
        await page.emulateMedia({ colorScheme: theme.scheme })
        await open(view.scenario)
        // First run skips home: it is already the ready view.
        if (view.scenario !== 'firstRun') {
          await expect(page.locator('#line-status')).not.toHaveText('Carregando…')
        }
        await view.go?.(page)
        await expect(page.locator(view.ready).first()).toBeVisible()
        await expect(page.locator('html')).toHaveAttribute('data-theme', theme.scheme)

        const measurement = await page.evaluate(async (square) => {
          await document.fonts.ready
          const visible = [...document.querySelectorAll<HTMLElement>(square)].filter((e) => e.offsetParent !== null)
          const color = (value) => {
            const probe = document.createElement('i')
            probe.style.color = value
            document.body.append(probe)
            const resolved = getComputedStyle(probe).color
            probe.remove()
            return resolved
          }
          const record = document.querySelector<HTMLElement>('[data-view]:not([hidden]) .btn-rec')
          return {
            families: [...document.fonts].filter((f) => f.status === 'loaded').map((f) => f.family.replaceAll('"', '')),
            scroll: document.documentElement.scrollWidth - document.documentElement.clientWidth,
            rounded: visible
              .filter((e) => getComputedStyle(e).borderRadius !== '0px')
              .map((e) => `${e.tagName.toLowerCase()}#${e.id}.${e.className}`),
            record: record && {
              color: getComputedStyle(record).backgroundColor,
              expected: color('var(--color-rec)'),
              pressed: record.getAttribute('aria-pressed'),
            },
          }
        }, SQUARE)

        expect(measurement.families).toContain('Archivo')
        expect(measurement.scroll, 'rolagem horizontal').toBeLessThanOrEqual(0)
        expect(measurement.rounded).toEqual([])
        if (measurement.record && measurement.record.pressed === 'false') {
          expect(measurement.record.color).toBe(measurement.record.expected)
        }
        await mkdir(SCREENSHOTS, { recursive: true })
        await page.screenshot({ path: path.join(SCREENSHOTS, `${view.name}-${size.name}-${theme.name}.png`), fullPage: true })
        expect(externalRequests).toEqual([])
      })
    }
  }
}

test("the chosen theme overrides the system and follows it again under System", async ({ open, page }) => {
  await page.emulateMedia({ colorScheme: 'light' })
  await open()
  await page.locator('#open-settings').click()
  await expect(page.locator('input[name="theme"][value="system"]')).toBeChecked()
  await page.locator('#theme .seg-opt', { hasText: 'Escuro' }).click()
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
  // The next state poll does not undo the choice, nor does a system theme change override it.
  await page.waitForTimeout(1_200)
  await page.emulateMedia({ colorScheme: 'light' })
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
  await page.locator('#theme .seg-opt', { hasText: 'Claro' }).click()
  await page.emulateMedia({ colorScheme: 'dark' })
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light')
  await page.locator('#theme .seg-opt', { hasText: 'Sistema' }).click()
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
})

// The dictation indicator (spec 627): 320 × 64 near the clock, in both themes, while listening.
for (const theme of THEMES) {
  test(`dictation-indicator · 320x64 · ${theme.name}`, async ({ open, externalRequests, page }) => {
    await page.setViewportSize({ width: 320, height: 64 })
    await page.emulateMedia({ colorScheme: theme.scheme })
    await open()
    await page.goto('http://eclume.test/dictation-indicator.html')
    await expect(page.locator('#indicator-meter .dictation-indicator-bar')).toHaveCount(12)
    await page.evaluate(() => {
      const mock = (window as any).__mock
      mock.emit('dictation-changed', {
        phase: 'recording', slot: 2, hold: true, stage: 'listening',
        listening_since_ms: Date.now() - 42000, max_ms: 300000, template: 'E-mail',
      })
      mock.emit('dictation-level', 0.6)
    })
    await expect(page.locator('#indicator')).toHaveAttribute('data-state', 'listening')
    await expect(page.locator('#indicator')).not.toHaveAttribute('data-silent', '')
    await expect(page.locator('html')).toHaveAttribute('data-theme', theme.scheme)
    const measurement = await page.evaluate(async () => {
      await document.fonts.ready
      const root = document.querySelector<HTMLElement>('#indicator')!
      const parts = [root, ...root.querySelectorAll<HTMLElement>('*')]
      const box = root.getBoundingClientRect()
      const probe = document.createElement('i')
      probe.style.color = 'var(--color-rec)'
      document.body.append(probe)
      const rec = getComputedStyle(probe).color
      probe.remove()
      return {
        families: [...document.fonts].filter((f) => f.status === 'loaded').map((f) => f.family.replaceAll('"', '')),
        scroll: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        vertical: document.documentElement.scrollHeight - document.documentElement.clientHeight,
        rounded: parts.filter((e) => getComputedStyle(e).borderRadius !== '0px').map((e) => `${e.tagName}.${e.className}`),
        fits: box.width <= 320 && box.height <= 64,
        dot: getComputedStyle(root.querySelector('.dictation-indicator-dot')!).backgroundColor,
        rec,
      }
    })
    expect(measurement.families).toContain('Archivo')
    expect(measurement.scroll, 'rolagem horizontal').toBeLessThanOrEqual(0)
    expect(measurement.vertical, 'rolagem vertical').toBeLessThanOrEqual(0)
    expect(measurement.rounded).toEqual([])
    expect(measurement.fits).toBe(true)
    expect(measurement.dot).toBe(measurement.rec)
    await mkdir(SCREENSHOTS, { recursive: true })
    await page.screenshot({ path: path.join(SCREENSHOTS, `dictation-indicator-320x64-${theme.name}.png`) })
    expect(externalRequests).toEqual([])
  })
}
