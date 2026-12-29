import { cp, mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import type { AddressInfo } from 'node:net'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { type BrowserContext, type Page, type Worker, test as base, chromium, expect } from '@playwright/test'
import { build } from 'esbuild'
import type { Site } from '../src/sites/adapter.ts'
import { SITES } from '../src/sites/registry.ts'
import type { SyntheticCaption, SyntheticPage } from '../test/pages/page.ts'
import { FakeServer } from '../test/server.ts'

const PACKAGE = 'dist/eclume-extension'
export const TOKEN = 'eclp_browser'

/** The mock server on a port of this machine. */
export class Mock extends FakeServer {
  origin = ''
  private readonly http = createServer((request, response) => {
    const chunks: Buffer[] = []
    request.on('data', (chunk: Buffer) => chunks.push(chunk))
    request.on('end', () => {
      const path = (request.url ?? '').replace('/api/v1', '')
      const token = request.headers.authorization?.replace('Bearer ', '') ?? null
      const reply = this.handle(request.method ?? '', path, token, Buffer.concat(chunks).toString('utf8'))
      if (reply === 'down' || reply === 'lost') return void request.socket.destroy()
      response.writeHead(reply.status, { 'Content-Type': 'application/json', ...reply.headers })
      response.end(reply.body === undefined ? undefined : JSON.stringify(reply.body))
    })
  })

  async start(): Promise<this> {
    this.account(TOKEN)
    await new Promise<void>((resolve) => this.http.listen(0, '127.0.0.1', resolve))
    this.origin = `http://127.0.0.1:${(this.http.address() as AddressInfo).port}`
    return this
  }

  stop(): void {
    this.http.closeAllConnections()
    this.http.close()
  }

  said(): string[] {
    return this.closed.flatMap((track) => FakeServer.turns(track)).map((turn) => `${turn.name}: ${turn.text}`)
  }
}

type Wired = Window & { site: SyntheticPage; captions: SyntheticCaption[] }

/** The site's synthetic page, at the site's address, with the strict policies a real site has. */
export class Call {
  readonly page: Page
  constructor(page: Page) {
    this.page = page
  }
  join(title: string, captions = true) {
    return this.page.evaluate(([name, on]) => (window as unknown as Wired).site.join(name, { captions: on }), [title, captions] as const)
  }
  say(name: string, text: string) {
    return this.page.evaluate(([who, what]) => void ((window as unknown as Wired).captions = [(window as unknown as Wired).site.say(who, what)]), [name, text] as const)
  }
  grow(text: string) {
    return this.page.evaluate((what) => (window as unknown as Wired).captions[0]?.becomes(what), text)
  }
  leave() {
    return this.page.evaluate(() => (window as unknown as Wired).site.leave())
  }
  /** A real press of the page's own control that leaves. The call goes to nothing the adapter knows as outside. */
  async pressLeave() {
    const place = await this.page.evaluate(() => {
      const control = (window as unknown as Wired).site.leaveControl()
      control.addEventListener('click', (event) => {
        event.stopImmediatePropagation()
        document.body.replaceChildren()
      }, true)
      const { x, y, width, height } = control.getBoundingClientRect()
      return { x: x + width / 2, y: y + height / 2 }
    })
    await this.page.mouse.click(place.x, place.y)
  }
  captionsOn() {
    return this.page.evaluate(() => (window as unknown as Wired).site.captionsOn())
  }
  /** What the page holds outside its own body: the extension draws nothing in it. */
  added() {
    return this.page.evaluate(() => Array.from(document.documentElement.children, (node) => node.tagName).filter((name) => name !== 'HEAD' && name !== 'BODY'))
  }
}

const pageScript = (site: Site) =>
  build({
    stdin: {
      contents: `import { PAGES } from './test/pages/index.ts'; Object.assign(window, { site: new PAGES[${JSON.stringify(site.id)}](document), captions: [] })`,
      resolveDir: process.cwd(),
      loader: 'ts',
    },
    bundle: true, format: 'iife', write: false,
  }).then((result) => result.outputFiles[0]?.text ?? '')

/** The extension in a browser of its own, with a profile that lives as long as the test. */
export class Extension {
  context!: BrowserContext
  /** Every request a page or the worker made outside the mock server. */
  readonly outside: { url: string; headers: Record<string, string> }[] = []
  readonly site: Site
  /** The first address of the site. */
  readonly home: string
  private side: Page | null = null
  private id = ''
  private readonly folder: string
  private readonly language: string

  private constructor(site: Site, folder: string, language: string) {
    this.site = site
    this.home = new URL(site.origins[0] as string).origin
    this.folder = folder
    this.language = language
  }

  /**
   * `granted: false` loads the package as it was built. Otherwise the copy already has the permissions of
   * the site and of this machine: nobody can press the browser's own permission prompt in a test.
   */
  static async launch(site: Site, { granted = true, language = 'en' } = {}): Promise<Extension> {
    const folder = await mkdtemp(join(tmpdir(), 'eclume-extension-'))
    await cp(PACKAGE, join(folder, 'package'), { recursive: true })
    if (granted) {
      const file = join(folder, 'package/manifest.json')
      const manifest = JSON.parse(await readFile(file, 'utf8')) as Record<string, unknown>
      await writeFile(file, JSON.stringify({ ...manifest, host_permissions: [...site.origins, 'http://127.0.0.1/*', 'https://127.0.0.1/*'], permissions: [...(manifest['permissions'] as string[]), 'nativeMessaging'] }))
    }
    const extension = new Extension(site, folder, language)
    await extension.open()
    // The settings page opens by itself on install, and may take over a tab a test is opening.
    await expect.poll(() => extension.settingsPages().length).toBeGreaterThan(0)
    if (granted) for (const page of extension.settingsPages()) await page.close()
    return extension
  }

  async open(): Promise<void> {
    const extension = join(this.folder, 'package')
    this.context = await chromium.launchPersistentContext(join(this.folder, 'profile'), {
      channel: 'chromium',
      args: [`--disable-extensions-except=${extension}`, `--load-extension=${extension}`],
      env: { ...process.env, LANGUAGE: this.language } as Record<string, string>,
    })
    const source = await pageScript(this.site)
    await this.context.route(/^https?:\/\/(?!127\.0\.0\.1)/, (route) => {
      const request = route.request()
      const url = new URL(request.url())
      this.outside.push({ url: request.url(), headers: request.headers() })
      if (url.origin !== this.home) return route.abort()
      if (url.pathname === '/site.js') return route.fulfill({ contentType: 'text/javascript', body: source })
      return route.fulfill({
        contentType: 'text/html',
        headers: { 'Content-Security-Policy': "default-src 'none'; script-src 'self'; require-trusted-types-for 'script'" },
        body: `<!doctype html><title>${this.site.name}</title><body><script src="/site.js"></script></body>`,
      })
    })
  }

  private settingsPages(): Page[] {
    return this.context.pages().filter((page) => page.url().endsWith('/settings.html'))
  }

  /** A desktop app in this profile, which writes down what it is told of the calls. Its answer is `ok`, as the real one's. */
  async installApp(): Promise<() => Promise<string[]>> {
    const host = join(this.folder, 'app.mjs')
    const log = join(this.folder, 'told')
    const hosts = join(this.folder, 'profile/NativeMessagingHosts')
    await writeFile(host, `#!${process.execPath}
import { appendFileSync, readSync } from 'node:fs'
const read = (size) => { const part = Buffer.alloc(size); readSync(0, part); return part }
appendFileSync(${JSON.stringify(log)}, read(read(4).readUInt32LE()) + '\\n')
const answer = Buffer.from('{"ok":true}')
const size = Buffer.alloc(4)
size.writeUInt32LE(answer.length)
process.stdout.write(Buffer.concat([size, answer]))
`, { mode: 0o755 })
    await mkdir(hosts, { recursive: true })
    const id = new URL(await this.url('')).host
    await writeFile(join(hosts, 'io.github.holetz.eclume.json'), JSON.stringify({ name: 'io.github.holetz.eclume', description: 'eclume', path: host, type: 'stdio', allowed_origins: [`chrome-extension://${id}/`] }))
    return async () => (await readFile(log, 'utf8').catch(() => '')).split('\n').filter((line) => line !== '' && !line.includes('hello'))
  }

  async close(): Promise<void> {
    await this.context.close()
  }

  async dispose(): Promise<void> {
    await this.context.close().catch(() => undefined)
    await rm(this.folder, { recursive: true, force: true, maxRetries: 5 })
  }

  async worker(): Promise<Worker> {
    return this.context.serviceWorkers()[0] ?? (await this.context.waitForEvent('serviceworker'))
  }

  async url(file: string): Promise<string> {
    this.id ||= (await this.worker()).url()
    return new URL(file, this.id).href
  }

  async settings(): Promise<Page> {
    const page = await this.context.newPage()
    await page.goto(await this.url('settings.html'))
    return page
  }

  /** The popup reads the active tab, so `call` is brought to the front of it. */
  async popup(call: Call): Promise<Page> {
    const page = await this.context.newPage()
    await page.setViewportSize({ width: 340, height: 600 })
    await page.goto(await this.url('popup.html'))
    await call.page.bringToFront()
    return page
  }

  /** The connect flow and the site, as a person does them. */
  async setUp(origin: string, { captions = false } = {}): Promise<void> {
    const page = await this.settings()
    await page.getByLabel('Server address or pairing link').fill(origin)
    await page.getByText('Use an access token instead').click()
    await page.getByLabel('Access token with').fill(TOKEN)
    await page.getByRole('button', { name: 'Connect', exact: true }).click()
    await expect(page.getByText(`Connected to ${origin}`)).toBeVisible()
    await page.getByLabel(`Read calls on ${this.site.name}`).click()
    await expect(page.getByLabel(`Read calls on ${this.site.name}`)).toBeChecked()
    if (captions) {
      await page.getByLabel('Turn captions on when a call starts').click()
      await expect(page.getByLabel('Turn captions on when a call starts')).toBeChecked()
    }
    await page.close()
  }

  /** A tab at the site. */
  async visit(): Promise<Call> {
    const page = await this.context.newPage()
    await page.goto(this.home)
    return new Call(page)
  }

  /** What the icon says over a tab, asked from a file of the extension so the worker is not woken. */
  async icon(call: Call): Promise<string> {
    if (!this.side || this.side.isClosed()) {
      this.side = await this.context.newPage()
      await this.side.goto(await this.url('manifest.json'))
    }
    return this.side.evaluate(async (url) => {
      const tab = (await chrome.tabs.query({ url: `${url}/*` }))[0]
      return tab?.id === undefined ? 'no tab' : chrome.action.getBadgeText({ tabId: tab.id })
    }, new URL(call.page.url()).origin)
  }

  /** The disk refuses the worker, or takes what it stores again. */
  async breakStorage(broken: boolean): Promise<void> {
    await (await this.worker()).evaluate((fail) => {
      const scope = globalThis as unknown as { transaction?: IDBDatabase['transaction'] }
      scope.transaction ??= IDBDatabase.prototype.transaction
      const real = scope.transaction
      IDBDatabase.prototype.transaction = fail ? () => { throw new DOMException('no space', 'QuotaExceededError') } : real
    }, broken)
  }

  /** Stops the worker as the browser does when it is idle: its memory is gone. */
  async stopWorker(): Promise<void> {
    const page = await this.context.newPage()
    const session = await this.context.newCDPSession(page)
    const running = async () => (await session.send('Target.getTargets')).targetInfos.filter((t) => t.type === 'service_worker').map((t) => t.targetId)
    const [targetId] = await running()
    if (targetId) {
      await session.send('Target.closeTarget', { targetId })
      await expect.poll(async () => (await running()).includes(targetId)).toBe(false)
    }
    await page.close()
  }
}

export const test = base.extend<{ siteId: string; site: Site; server: Mock; extension: Extension }>({
  // Each project of playwright.config.ts is one site of the registry.
  siteId: ['', { option: true }],
  site: async ({ siteId }, use) => {
    const site = SITES.find(({ id }) => id === siteId)
    if (!site) throw new Error(`no site ${siteId}`)
    await use(site)
  },
  // eslint-disable-next-line no-empty-pattern
  server: async ({}, use) => {
    const server = await new Mock().start()
    await use(server)
    server.stop()
  },
  extension: async ({ site }, use) => {
    const extension = await Extension.launch(site)
    await use(extension)
    await extension.dispose()
  },
})
export { expect }
