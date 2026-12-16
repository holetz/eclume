// Commands the browser tests call on the Node side, where Playwright owns the page. A `beforeunload` dialog that
// nobody handles is accepted by Playwright (the page leaves), so a test that wants the browser's own leave prompt has
// to answer it: refuse it (the page stays) and report that it appeared.
import type { BrowserCommand } from 'vitest/node'

const dialogs: string[] = []
let watching = false

export const watchLeaveDialogs: BrowserCommand<[]> = ({ page }) => {
  dialogs.length = 0
  if (watching) return
  watching = true
  page.on('dialog', (dialog) => {
    dialogs.push(dialog.type())
    void dialog.dismiss()
  })
}

export const leaveDialogsSeen: BrowserCommand<[], string[]> = () => [...dialogs]
