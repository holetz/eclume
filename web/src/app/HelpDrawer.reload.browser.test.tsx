// The Reload button of the failed help drawer in real Chromium (npm run test:browser, on CI and the build host):
// with text typed, the browser's own leave prompt must appear. The prompt is not simulated: the button really reloads
// the page, and a `beforeunload` listener added in the same click is ignored by Chromium, so the listener has to be on
// the page before the click. Playwright dismisses a leave dialog nobody handles, which keeps the page where it is.
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router'
import { describe, expect, it, vi } from 'vitest'
import { commands, page, userEvent } from 'vitest/browser'
import { startI18n } from '../i18n'
import { watchChunkReload } from './chunkReload'
import { HelpDrawer } from './HelpDrawer'

// The drawer's body chunk fails to load, as after a deploy or a network drop.
vi.mock('../features/help/HelpDrawerBody', () => {
  throw new Error('Failed to fetch dynamically imported module')
})

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms))

declare module 'vitest/browser' {
  interface BrowserCommands {
    watchLeaveDialogs: () => Promise<void>
    leaveDialogsSeen: () => Promise<string[]>
  }
}

describe('help drawer Reload in the browser', () => {
  it('keeps the page and the typed text when the leave prompt is refused', async () => {
    await startI18n('pt-BR')
    // As in `main.tsx`: it is what notes the fields the person touched.
    const stopWatching = watchChunkReload()
    const host = document.createElement('div')
    document.body.append(host)
    createRoot(host).render(
      <MemoryRouter>
        <textarea aria-label="Composer" />
        <HelpDrawer pageKey={null} onClose={() => {}} />
      </MemoryRouter>,
    )
    const reload = page.getByRole('button', { name: 'Recarregar' })
    await expect.element(reload).toBeVisible()

    const composer = page.getByRole('textbox', { name: 'Composer' })
    await commands.watchLeaveDialogs()
    await userEvent.fill(composer, 'draft that must survive')
    // A mark that only the page that is still alive can read back after the click.
    const survived = Symbol.for('eclume-help-reload-survived')
    ;(window as unknown as Record<symbol, boolean>)[survived] = true

    await userEvent.click(reload)
    // Long enough for a reload that nothing stopped to have happened.
    await wait(1500)

    expect(await commands.leaveDialogsSeen(), 'the browser asked before leaving').toEqual(['beforeunload'])
    expect((window as unknown as Record<symbol, boolean>)[survived], 'the page was reloaded without asking').toBe(true)
    expect((document.querySelector('textarea') as HTMLTextAreaElement).value).toBe('draft that must survive')
    stopWatching()
  })
})
