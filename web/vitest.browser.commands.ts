// Commands the browser tests call on the Node side, where Playwright owns the browser.
import type { BrowserCommand } from 'vitest/node'

export interface HelpReloadResult {
  /** The kinds of dialog the browser raised when Reload was pressed. */
  dialogs: string[]
  /** Whether the same page, with the text typed in it, was still there after the press. */
  pageSurvived: boolean
  textKept: boolean
}

/**
 * The failed help drawer in a real top-level Chromium page (a leave prompt is decided differently in an iframe, which
 * is where the test itself runs): type, press Reload, and refuse the leave prompt if one appears. A `beforeunload`
 * dialog nobody answers is accepted by Playwright and the page leaves, so the answer is part of the proof.
 */
export const reloadFailedHelpDrawer: BrowserCommand<[], HelpReloadResult> = async ({ context, page: testPage }) => {
  const origin = new URL(testPage.url()).origin
  const page = await context.newPage()
  try {
    // The drawer's body is a lazy chunk: aborting its request is the failed chunk of a stale deploy.
    await page.route('**/features/help/HelpDrawerBody*', (route) => route.abort())
    const dialogs: string[] = []
    page.on('dialog', (dialog) => {
      dialogs.push(dialog.type())
      void dialog.dismiss()
    })
    await page.goto(`${origin}/src/app/helpDrawerHarness.html`)
    const composer = page.getByRole('textbox', { name: 'Composer' })
    await composer.fill('draft that must survive')
    await page.evaluate(() => Object.assign(window, { eclumeSurvived: true }))
    await page.getByRole('button', { name: 'Recarregar' }).click()
    // Long enough for a reload that nothing stopped to have happened.
    await page.waitForTimeout(1500)
    const state = await page
      .evaluate(() => ({
        survived: (window as unknown as { eclumeSurvived?: boolean }).eclumeSurvived === true,
        text: document.querySelector('textarea')?.value ?? '',
      }))
      .catch(() => ({ survived: false, text: '' }))
    return { dialogs, pageSurvived: state.survived, textKept: state.text === 'draft that must survive' }
  } finally {
    await page.close({ runBeforeUnload: false })
  }
}
