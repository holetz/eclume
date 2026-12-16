// The Reload button of the failed help drawer in real Chromium (npm run test:browser, on CI and the build host): with
// text typed, the browser's own leave prompt must appear and refusing it keeps the page and the text. Nothing is
// simulated: the button really reloads a top-level page, and Chromium ignores a `beforeunload` listener added in the
// same click, so the listener has to be on the page before the click (the page is `helpDrawerHarness.html`, driven by
// the `reloadFailedHelpDrawer` command in `vitest.browser.commands.ts`).
import { commands, server } from 'vitest/browser'
import { describe, expect, it } from 'vitest'
import type { HelpReloadResult } from '../../vitest.browser.commands'

declare module 'vitest/browser' {
  interface BrowserCommands {
    reloadFailedHelpDrawer: () => Promise<HelpReloadResult>
  }
}

describe('help drawer Reload in the browser', () => {
  it('asks before reloading with text typed, and refusing keeps the page and the text', async ({ skip }) => {
    // The leave prompt that a same-click listener misses is Chromium's; the other engines decide it differently.
    skip(server.browser !== 'chromium', 'o aviso de saída tardio é contrato só no Chromium')
    const result = await commands.reloadFailedHelpDrawer()
    expect(result.dialogs, 'the browser asked before leaving').toEqual(['beforeunload'])
    expect(result.pageSurvived, 'the page was reloaded without asking').toBe(true)
    expect(result.textKept).toBe(true)
  })
})
