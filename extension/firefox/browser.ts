// The built Firefox package, as a temporary add-on in a Firefox of its own, over the synthetic page of each
// site. The package is loaded as it was built: nothing is added to its manifest.
import { execFileSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { mkdtemp, rm } from 'node:fs/promises'
import { type Server, createServer as createHttp } from 'node:http'
import { createServer as createHttps } from 'node:https'
import { type AddressInfo, type Socket, connect } from 'node:net'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { test as base, expect } from '@playwright/test'
import { build } from 'esbuild'
import { Mock, TOKEN } from '../e2e/browser.ts'
import { FIREFOX_ID } from '../src/manifest.ts'
import type { Site } from '../src/sites/adapter.ts'
import { SITES } from '../src/sites/registry.ts'
import { Marionette } from './marionette.ts'

const UUID = 'b7d0c1f4-5a2e-4f6b-9c3d-2e8a1f0b6c59'
const PACKAGE = resolve('dist/eclume-firefox')

/**
 * The only way out of the browser: the site's addresses go to a local server with the synthetic page, and
 * everything else is refused. The mock server on 127.0.0.1 is reached directly.
 */
class Web {
  /** What reached the site's addresses. */
  readonly requests: { url: string; headers: Record<string, unknown> }[] = []
  port = 0
  private readonly sockets = new Set<Socket>()
  private proxy!: Server
  private secure!: ReturnType<typeof createHttps>

  static async start(site: Site, folder: string): Promise<Web> {
    const web = new Web()
    const script = (
      await build({
        stdin: {
          contents: `import { PAGES } from './test/pages/index.ts'; Object.assign(window, { site: new PAGES[${JSON.stringify(site.id)}](document), captions: [] })`,
          resolveDir: process.cwd(),
          loader: 'ts',
        },
        bundle: true, format: 'iife', write: false,
      })
    ).outputFiles[0]?.text
    const [key, cert] = [join(folder, 'key.pem'), join(folder, 'cert.pem')]
    execFileSync('openssl', ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj', '/CN=site', '-keyout', key, '-out', cert], { stdio: 'ignore' })
    web.secure = createHttps({ key: readFileSync(key), cert: readFileSync(cert) }, (request, response) => {
      web.requests.push({ url: `https://${request.headers.host}${request.url}`, headers: request.headers })
      if (request.url === '/site.js') return void response.writeHead(200, { 'Content-Type': 'text/javascript' }).end(script)
      response.writeHead(200, { 'Content-Type': 'text/html', 'Content-Security-Policy': "default-src 'none'; script-src 'self'; require-trusted-types-for 'script'" })
      response.end(`<!doctype html><title>${site.name}</title><body><script src="/site.js"></script></body>`)
    })
    await new Promise<void>((done) => web.secure.listen(0, '127.0.0.1', done))
    const hosts = new Set(site.origins.map((origin) => `${new URL(origin.replace('/*', '')).host}:443`))
    web.proxy = createHttp((_, response) => void response.writeHead(403).end())
    web.proxy.on('connect', (request, socket: Socket, head: Buffer) => {
      socket.on('error', () => undefined)
      if (!hosts.has(request.url ?? '')) return void socket.end('HTTP/1.1 403 Forbidden\r\n\r\n')
      const upstream = connect((web.secure.address() as AddressInfo).port, '127.0.0.1', () => {
        // Sockets, not a document.
        // eslint-disable-next-line no-restricted-syntax
        socket.write('HTTP/1.1 200 Connection Established\r\n\r\n')
        // eslint-disable-next-line no-restricted-syntax
        upstream.write(head)
        socket.pipe(upstream).pipe(socket)
      })
      upstream.on('error', () => socket.destroy())
      web.sockets.add(socket).add(upstream)
    })
    await new Promise<void>((done) => web.proxy.listen(0, '127.0.0.1', done))
    web.port = (web.proxy.address() as AddressInfo).port
    return web
  }

  stop(): void {
    for (const socket of this.sockets) socket.destroy()
    this.secure.closeAllConnections()
    this.secure.close()
    this.proxy.closeAllConnections()
    this.proxy.close()
  }
}

/** One tab, by its handle: every step switches to it first. */
export class Tab {
  private readonly browser: Marionette
  readonly handle: string
  constructor(browser: Marionette, handle: string) {
    this.browser = browser
    this.handle = handle
  }

  private async switch(focus = false): Promise<void> {
    await this.browser.send('WebDriver:SwitchToWindow', { handle: this.handle, focus })
  }
  async front(): Promise<void> {
    await this.switch(true)
  }
  async run<T>(script: string, args: unknown[] = []): Promise<T> {
    await this.switch()
    return this.browser.run<T>(script, args)
  }
  /** The text a person sees. */
  text(): Promise<string> {
    return this.run<string>('return document.body.innerText')
  }
  /** A real press on the element the script returns, awaited until it is there. */
  private async press(what: string, script: string, args: unknown[]): Promise<string> {
    let id: string | null = null
    await expect
      .poll(async () => {
        await this.switch()
        id = await this.browser.element(script, args)
        return id !== null
      }, { message: what })
      .toBe(true)
    await this.browser.send('WebDriver:ElementClick', { id })
    return id as unknown as string
  }
  async click(css: string): Promise<void> {
    await this.press(css, 'return document.querySelector(args[0])', [css])
  }
  async button(name: string): Promise<void> {
    await this.press(name, `return [...document.querySelectorAll('button, summary')].find((node) => node.textContent.trim() === args[0]) ?? null`, [name])
  }
  private static readonly BY_LABEL = `return [...document.querySelectorAll('label')].find((node) => node.textContent.includes(args[0]))?.control ?? null`
  async toggle(label: string): Promise<void> {
    await this.press(label, Tab.BY_LABEL, [label])
  }
  checked(label: string): Promise<boolean> {
    return this.run<boolean>(`return [...document.querySelectorAll('label')].find((node) => node.textContent.includes(args[0]))?.control?.checked === true`, [label])
  }
  async fill(css: string, value: string): Promise<void> {
    const id = await this.press(css, 'return document.querySelector(args[0])', [css])
    await this.browser.send('WebDriver:ElementClear', { id })
    await this.browser.send('WebDriver:ElementSendKeys', { id, text: value })
  }
  async reload(): Promise<void> {
    await this.switch()
    await this.browser.send('WebDriver:Refresh')
  }
  async leaveThePage(): Promise<void> {
    await this.switch()
    await this.browser.send('WebDriver:Navigate', { url: 'about:blank' })
  }
  async close(): Promise<void> {
    await this.switch()
    // The driver keeps a current window: another one, or the next command has none.
    const [next] = await this.browser.send<string[]>('WebDriver:CloseWindow')
    await this.browser.send('WebDriver:SwitchToWindow', { handle: next, focus: false })
  }
}

/** The site's synthetic page. */
export class Call {
  readonly tab: Tab
  private readonly browser: Marionette
  constructor(browser: Marionette, tab: Tab) {
    this.browser = browser
    this.tab = tab
  }
  /** Enters a call and nothing more: for a page that must not be read. */
  enter(title: string, captions = true) {
    return this.tab.run('window.site.join(args[0], { captions: args[1] })', [title, captions])
  }
  /**
   * Enters a call that is read. Firefox runs the page script a moment after the page loads, and what is on
   * the page before that is left out, so nothing is said until the sign is there.
   */
  async join(title: string, captions = true): Promise<void> {
    await this.enter(title, captions)
    await expect.poll(() => this.signs()).toBe(1)
  }
  say(name: string, text: string) {
    return this.tab.run('window.captions = [window.site.say(args[0], args[1])]', [name, text])
  }
  grow(text: string) {
    return this.tab.run('window.captions[0].becomes(args[0])', [text])
  }
  leave() {
    return this.tab.run('window.site.leave()')
  }
  captionsOn() {
    return this.tab.run<boolean>('return window.site.captionsOn()')
  }
  setCaptions(on: boolean) {
    return this.tab.run('window.site.setCaptions(args[0])', [on])
  }
  signs() {
    return this.tab.run<number>(`return document.querySelectorAll('eclume-badge').length`)
  }
  /** A real press of the last control of the sign, the one that turns the call off or on. */
  async pressSign(): Promise<void> {
    await expect.poll(() => this.signs()).toBe(1)
    const [x, y] = await this.tab.run<[number, number]>(`const box = document.querySelector('eclume-badge').getBoundingClientRect(); return [Math.round(box.right - 20), Math.round(box.top + box.height / 2)]`)
    const actions = [{ type: 'pointerMove', duration: 0, x, y, origin: 'viewport' }, { type: 'pointerDown', button: 0 }, { type: 'pointerUp', button: 0 }]
    await this.browser.send('WebDriver:PerformActions', { actions: [{ type: 'pointer', id: 'mouse', actions }] })
  }
}

/** The extension in a Firefox of its own, with a profile that lives as long as the test. */
export class Extension {
  readonly site: Site
  /** The first address of the site. */
  readonly home: string
  web!: Web
  private browser!: Marionette
  private folder = ''
  private side: Tab | null = null

  private constructor(site: Site) {
    this.site = site
    this.home = new URL((site.origins[0] as string).replace('/*', '')).origin
  }

  static async launch(site: Site): Promise<Extension> {
    const extension = new Extension(site)
    extension.folder = await mkdtemp(join(tmpdir(), 'eclume-firefox-'))
    extension.web = await Web.start(site, extension.folder)
    const proxy = { host: '127.0.0.1', port: extension.web.port }
    extension.browser = await Marionette.start(extension.folder, {
      // A fixed address for the extension's pages.
      'extensions.webextensions.uuids': JSON.stringify({ [FIREFOX_ID]: UUID }),
      // The permission prompt answers yes: a test cannot press it. What is asked for is what Firefox takes.
      'extensions.webextOptionalPermissionPrompts': false,
      'network.proxy.type': 1,
      'network.proxy.http': proxy.host,
      'network.proxy.http_port': proxy.port,
      'network.proxy.ssl': proxy.host,
      'network.proxy.ssl_port': proxy.port,
      'network.captive-portal-service.enabled': false,
      'network.connectivity-service.enabled': false,
      'browser.shell.checkDefaultBrowser': false,
    })
    await extension.browser.send('Addon:Install', { path: PACKAGE, temporary: true })
    // The settings page opens by itself on install.
    await expect.poll(() => extension.extensionPages()).toContain(extension.url('settings.html'))
    await extension.browser.chrome(`for (const tab of [...gBrowser.tabs]) if (tab.linkedBrowser.currentURI.scheme === 'moz-extension') { if (gBrowser.tabs.length === 1) gBrowser.addTrustedTab('about:blank'); gBrowser.removeTab(tab) }`)
    const [handle] = await extension.handles()
    await extension.browser.send('WebDriver:SwitchToWindow', { handle })
    return extension
  }

  async dispose(): Promise<void> {
    await this.browser?.stop()
    this.web?.stop()
    await rm(this.folder, { recursive: true, force: true, maxRetries: 5 })
  }

  url(file: string): string {
    return `moz-extension://${UUID}/${file}`
  }

  private handles(): Promise<string[]> {
    return this.browser.send<string[]>('WebDriver:GetWindowHandles')
  }

  private extensionPages(): Promise<string[]> {
    return this.browser.chrome<string[]>(`return gBrowser.tabs.map((tab) => tab.linkedBrowser.currentURI.spec).filter((url) => url.startsWith('moz-extension:'))`)
  }

  private async newTab(open: () => Promise<unknown>): Promise<Tab> {
    const before = new Set(await this.handles())
    await open()
    let handle = ''
    await expect.poll(async () => (handle = (await this.handles()).find((each) => !before.has(each)) ?? '')).not.toBe('')
    return new Tab(this.browser, handle)
  }

  /** A page of the extension, opened by Firefox itself: a page or a driver may not navigate there. */
  async open(file: string): Promise<Tab> {
    const tab = await this.newTab(() =>
      this.browser.chrome('gBrowser.selectedTab = gBrowser.addTrustedTab(args[0])', [this.url(file)]))
    await expect.poll(() => tab.run<string>(`return document.readyState === 'complete' ? location.href : ''`)).toBe(this.url(file))
    return tab
  }

  settings(): Promise<Tab> {
    return this.open('settings.html')
  }

  /** The popup reads the active tab, so `call` is brought to the front of it. */
  async popup(call: Call): Promise<Tab> {
    const page = await this.open('popup.html')
    await call.tab.front()
    return page
  }

  /** The connect flow and the site, as a person does them. */
  async setUp(origin: string, { captions = false } = {}): Promise<void> {
    const page = await this.settings()
    await page.fill('#address', origin)
    await page.button('Use an access token instead')
    await page.fill('#token', TOKEN)
    await page.button('Connect')
    await expect.poll(() => page.text()).toContain(`Connected to ${origin}`)
    await this.turnOn(page)
    if (captions) {
      await page.toggle('Turn captions on when a call starts')
      await expect.poll(() => page.checked('Turn captions on when a call starts')).toBe(true)
    }
    await page.close()
  }

  /** The site checked in the settings, with its page script registered: a tab opened before that is read too late. */
  async turnOn(page: Tab): Promise<void> {
    await page.toggle(`Read calls on ${this.site.name}`)
    await expect.poll(() => page.checked(`Read calls on ${this.site.name}`)).toBe(true)
    await expect.poll(() => page.run<number>('return (await browser.scripting.getRegisteredContentScripts()).length')).toBeGreaterThan(0)
  }

  /** A tab at the site. */
  async visit(): Promise<Call> {
    const tab = await this.newTab(() => this.browser.send('WebDriver:NewWindow', { type: 'tab' }))
    await tab.front()
    await this.browser.send('WebDriver:Navigate', { url: this.home })
    return new Call(this.browser, tab)
  }

  /** What the icon says over a tab, asked from a file of the extension so the background is not woken. */
  async icon(): Promise<string> {
    this.side ??= await this.open('manifest.json')
    return this.side.run<string>(
      `const [tab] = await browser.tabs.query({ url: args[0] + '/*' })
       return tab ? browser.action.getBadgeText({ tabId: tab.id }) : 'no tab'`,
      [this.home],
    )
  }

  private background<T>(script: string): Promise<T> {
    return this.browser.chrome<T>(`const { extension } = WebExtensionPolicy.getByID(args[0]); ${script}`, [FIREFOX_ID])
  }

  /** Stops the event page as Firefox does when it is idle: its memory is gone. */
  async stopBackground(): Promise<void> {
    await expect.poll(() => this.background<string>('return extension.backgroundState')).toBe('running')
    await this.background('await extension.terminateBackground()')
    await expect.poll(() => this.background<string>('return extension.backgroundState')).not.toBe('running')
  }
}


export const test = base.extend<{ siteId: string; site: Site; server: Mock; extension: Extension }>({
  // Each project of playwright.firefox.config.ts is one site of the registry.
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
