// Commands the browser tests call on the Node side, where Playwright owns the browser.
import type {} from '@vitest/browser-playwright'
import react from '@vitejs/plugin-react'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { extname, join } from 'node:path'
import { build } from 'vite'
import type { BrowserCommand } from 'vitest/node'

export interface HelpReloadResult {
  /** The kinds of dialog the browser raised when Reload was pressed. */
  dialogs: string[]
  /** Whether the same page, with the text typed in it, was still there after the press. */
  pageSurvived: boolean
  textKept: boolean
}

const TYPES: Record<string, string> = {
  '.html': 'text/html',
  '.js': 'text/javascript',
  '.css': 'text/css',
  '.svg': 'image/svg+xml',
  '.json': 'application/json',
}

/**
 * The failed help drawer in a real top-level page, BUILT as in production. Two things a test in the usual place would
 * get wrong: Chromium decides the leave prompt differently in an iframe (where the test runs), and a dev server's client
 * registers a `beforeunload` listener of its own, which hides the bug (it is seen only on a page that has none before
 * the click). The page is built from `helpDrawerHarness.html`, served from a temporary directory, and driven with real
 * input: type, press Reload, and refuse the leave prompt if one appears. A `beforeunload` dialog nobody answers is
 * accepted by Playwright and the page leaves, so the answer is part of the proof.
 */
export const reloadFailedHelpDrawer: BrowserCommand<[], HelpReloadResult> = async ({ context, project }) => {
  const root = project.config.root
  const outDir = await mkdtemp(join(tmpdir(), 'eclume-help-harness-'))
  const server = createServer((request, response) => {
    const path = new URL(request.url ?? '/', 'http://localhost').pathname
    readFile(join(outDir, path)).then(
      (body) => {
        response.writeHead(200, { 'Content-Type': TYPES[extname(path)] ?? 'application/octet-stream' })
        response.end(body)
      },
      () => {
        response.writeHead(404)
        response.end()
      },
    )
  })
  const page = await context.newPage()
  try {
    await build({
      root,
      configFile: false,
      logLevel: 'silent',
      plugins: [react()],
      build: { outDir, emptyOutDir: true, rollupOptions: { input: join(root, 'src/app/helpDrawerHarness.html') } },
    })
    await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve))
    const address = server.address()
    const origin = `http://127.0.0.1:${typeof address === 'object' && address ? address.port : 0}`
    // The drawer's body is a lazy chunk: aborting its request is the failed chunk of a stale deploy.
    await page.route('**/HelpDrawerBody*', (route) => route.abort())
    const dialogs: string[] = []
    page.on('dialog', (dialog) => {
      dialogs.push(dialog.type())
      void dialog.dismiss()
    })
    await page.goto(`${origin}/src/app/helpDrawerHarness.html`)
    const composer = page.getByRole('textbox', { name: 'Composer' })
    await composer.click()
    await page.keyboard.type('draft that must survive')
    await page.evaluate('window.eclumeSurvived = true')
    await page.getByRole('button', { name: 'Recarregar' }).click({ noWaitAfter: true })
    // Long enough for a reload that nothing stopped to have happened.
    await page.waitForTimeout(1500)
    const state = await page
      .evaluate<{ survived: boolean; text: string }>(
        "({ survived: window.eclumeSurvived === true, text: document.querySelector('textarea')?.value ?? '' })",
      )
      .catch(() => ({ survived: false, text: '' }))
    return { dialogs, pageSurvived: state.survived, textKept: state.text === 'draft that must survive' }
  } finally {
    await page.close({ runBeforeUnload: false })
    await new Promise((resolve) => server.close(resolve))
    await rm(outDir, { recursive: true, force: true })
  }
}
