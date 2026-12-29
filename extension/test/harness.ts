import { randomUUID } from 'node:crypto'
import { IDBFactory, IDBKeyRange } from 'fake-indexeddb'
import { JSDOM } from 'jsdom'
import { type Browser, type ConnectError, type Icons, Service, type State } from '../src/background/service.ts'
import { type From, pageMessage, uiMessage } from '../src/background/messages.ts'
import { type Badge, Recorder } from '../src/content/recorder.ts'
import { Database } from '../src/core/db.ts'
import type { News } from '../src/core/follow.ts'
import type { CallReply } from '../src/core/calls.ts'
import type { Site } from '../src/sites/adapter.ts'
import { SITES } from '../src/sites/registry.ts'
import { PAGES } from './pages/index.ts'
import type { SyntheticPage } from './pages/page.ts'
import { FakeServer } from './server.ts'

globalThis.IDBKeyRange = IDBKeyRange

export const ORIGIN = 'https://eclume.example.com'
export const OTHER = 'https://other.example.com'
export const TOKEN = 'eclp_first'
export const START = Date.UTC(2026, 0, 15, 13, 0, 0)

/** One tab with the page script in it. */
export class Tab {
  readonly page: SyntheticPage
  badge: Badge | null = null
  recorder: Recorder
  documentId = randomUUID()
  readonly doc: Document
  private readonly h: Harness
  readonly id: number

  constructor(h: Harness, id: number) {
    this.h = h
    this.id = id
    this.doc = new JSDOM('<!doctype html><body></body>').window.document
    const Page = PAGES[h.site.id]
    if (!Page) throw new Error(`no synthetic page for ${h.site.id}`)
    this.page = new Page(this.doc)
    this.recorder = this.script()
  }

  private script(): Recorder {
    return new Recorder({
      doc: this.doc,
      adapter: this.h.site.adapter,
      now: () => this.h.now,
      show: (badge) => (this.badge = badge),
      send: async (message) => {
        this.h.busy += 1
        try {
          // What crosses to the worker is a copy, checked as the real one is.
          const parsed = pageMessage(JSON.parse(JSON.stringify(message)))
          if (!parsed) throw new Error('refused')
          const from = { kind: 'page', site: this.h.site, tabId: this.id, documentId: this.documentId } as Extract<From, { kind: 'page' }>
          if (this.h.workerFails) throw new Error('worker failed')
          const reply = await this.h.service.page(parsed, from)
          if (this.h.slow) await this.h.slow
          if (this.h.answersLost) throw new Error('no answer')
          return JSON.parse(JSON.stringify(reply)) as CallReply
        } finally {
          this.h.busy -= 1
        }
      },
    })
  }

  /** The extension was updated: another copy of the script takes over the same page. */
  replaceScript(): void {
    this.recorder = this.script()
  }
}

/** The site the suites run over: the first of the registry, unless the vitest project names another. */
function defaultSite(): Site {
  const id = process.env['ECLUME_SITE']
  const site = id ? SITES.find((s) => s.id === id) : SITES[0]
  if (!site) throw new Error(`no site ${id}`)
  return site
}

/** The extension around a fake browser and a fake server, with a clock the test moves. */
export class Harness {
  now = START
  busy = 0
  workerFails = false
  /** The worker does what is asked, and its answer never gets to the page. */
  answersLost = false
  /** While set, the worker's answers do not arrive. */
  slow: Promise<void> | null = null
  readonly server = new FakeServer()
  readonly site: Site
  readonly granted = new Set<string>()
  readonly openTabs = new Map<number, Tab>()
  scripts: string[] = []
  icons: Icons = { all: 'off', tabs: new Map() }
  awake = false
  /** The popup or the settings page is open. */
  visible = false
  /** What the desktop app was told, or null while the person does not allow it. */
  told: string[] | null = null
  appThere = true
  /** The person allowed it, and this worker cannot do it yet. */
  appStarting = false
  service!: Service
  origins = [ORIGIN]
  private readonly idb = new IDBFactory()
  private generation = 0

  constructor(site: Site = defaultSite()) {
    this.site = site
    this.server.account(TOKEN)
    this.restartWorker()
  }

  /** The browser stopped the worker: what was in memory and on the wire is gone, the disk stays. */
  restartWorker(): void {
    this.generation += 1
    this.service = this.worker()
  }

  /** Another worker over the same disk. */
  worker(): Service {
    const generation = this.generation
    globalThis.indexedDB = this.idb
    const alive = <T>(work: () => Promise<T>): Promise<T> => (generation === this.generation ? work() : new Promise<T>(() => undefined))
    const browser: Browser = {
      allowed: async (origins) => origins.every((origin) => this.granted.has(origin)),
      release: async (origin) => void this.granted.delete(`${origin}/*`),
      tabs: async () => new Set(this.openTabs.keys()),
      runOn: async (sites) => void (this.scripts = sites.map((site) => site.id)),
      nudge: async (tabs) => tabs.forEach((id) => this.openTabs.get(id)?.recorder.nudge()),
      wake: async (on) => void (this.awake = on),
      show: async (icons) => void (this.icons = icons),
      visible: async () => this.visible,
      system: async () => 'linux',
      appAccess: async () => (this.told === null ? 'no' : this.appStarting ? 'starting' : 'yes'),
      tellApp: async (news: News | { type: 'hello' }) => {
        if (this.appThere && news.type !== 'hello') this.told?.push(`${news.type} ${this.nameOf(news.call)}`)
        return this.appThere
      },
      deviceName: () => 'Browser extension',
    }
    return new Service({
      db: new Database(),
      browser,
      now: () => this.now,
      fetch: (url, init) =>
        alive(async () => {
          const response = await this.server.fetch(this.origins)(url, init)
          return alive(async () => response)
        }),
    })
  }

  async settled(): Promise<void> {
    for (let quiet = 0; quiet < 12; quiet = this.busy > 0 ? 0 : quiet + 1) await new Promise((resolve) => setTimeout(resolve, 1))
  }

  /** Time passes: the page scripts look at their pages every second and at the end. */
  async wait(ms = 1_000): Promise<void> {
    for (let left = ms; left > 0; left -= 1_000) {
      this.now += Math.min(left, 1_000)
      for (const tab of this.openTabs.values()) tab.recorder.tick()
      await this.settled()
    }
  }

  /** A minute of the alarm. */
  async tick(ms = 60_000): Promise<void> {
    this.now += ms
    await this.service.tick()
    await this.service.idle()
    await this.settled()
  }

  async ui(message: unknown): Promise<State & { error?: ConnectError; ok?: true }> {
    const parsed = uiMessage(message)
    if (!parsed) throw new Error('refused')
    const reply = await this.service.ui(parsed)
    await this.settled()
    return reply as State & { error?: ConnectError; ok?: true }
  }

  state(tab?: Tab): Promise<State> {
    return this.ui({ type: 'ui/state', tabId: tab?.id ?? null })
  }

  async connect(token = TOKEN, origin = ORIGIN): Promise<{ error?: ConnectError; ok?: true }> {
    this.granted.add(`${origin}/*`)
    return this.ui({ type: 'ui/connect', address: origin, code: '', token })
  }

  async allowSite({ captions = false } = {}): Promise<void> {
    for (const origin of this.site.origins) this.granted.add(origin)
    await this.ui({ type: 'ui/site', site: this.site.id, enabled: true, captions })
  }

  /** Connected and turned on for the site. */
  static async ready(options: { captions?: boolean; site?: Site } = {}): Promise<Harness> {
    const h = new Harness(options.site)
    await h.connect()
    await h.allowSite(options)
    return h
  }

  open(id = 1): Tab {
    const tab = new Tab(this, id)
    this.openTabs.set(id, tab)
    tab.recorder.tick()
    return tab
  }

  /** The tab is closed: the page says goodbye, unless it crashed. */
  async closeTab(tab: Tab, { crashed = false } = {}): Promise<void> {
    if (!crashed) tab.recorder.close()
    this.openTabs.delete(tab.id)
    await this.settled()
    await this.service.tick()
    await this.service.idle()
    await this.settled()
  }

  /** The calls the app knows, in the order they were told: A, B, C. */
  private readonly named: string[] = []
  private nameOf(call: string): string {
    if (!this.named.includes(call)) this.named.push(call)
    return String.fromCharCode(65 + this.named.indexOf(call))
  }

  /** Leaves the call and lets the end be noticed and sent. */
  async leave(tab: Tab): Promise<void> {
    tab.page.leave()
    await this.wait(7_000)
    await this.service.idle()
    await this.settled()
  }

  /** `name: text` of everything the server holds in closed tracks, in order. */
  sent(): string[] {
    return this.server.closed
      .sort((a, b) => a.started_at.localeCompare(b.started_at))
      .flatMap((track) => FakeServer.turns(track))
      .map((turn) => `${turn.name}: ${turn.text}`)
  }
}
