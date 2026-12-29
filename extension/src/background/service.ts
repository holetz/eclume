import { type Fetch, call as request } from '../core/api.ts'
import { parseAddress } from '../core/address.ts'
import { type CallReply, type Gate, type Page, callOf, endCall, eraseCall, leaveCall, reap, report, settle, startCall, turnCall } from '../core/calls.ts'
import type { Database, Tx } from '../core/db.ts'
import { type News, follow } from '../core/follow.ts'
import type { Call, Connection, Outcome, Problem, Reading, SiteSettings } from '../core/model.ts'
import { Outbox, deleteTrack, forgetTrack, retryTrack } from '../core/outbox.ts'
import { SITES, siteOf } from '../sites/registry.ts'
import type { Site } from '../sites/adapter.ts'
import type { From, PageMessage, UiMessage } from './messages.ts'

/** What the service asks of the browser. `chrome.ts` is the real one. */
export interface Browser {
  allowed(origins: string[]): Promise<boolean>
  /** Gives back the permission for an origin the extension no longer uses. */
  release(origin: string): Promise<void>
  tabs(): Promise<Set<number>>
  /** Runs the page script on these sites, in the tabs already open too, and on no other. */
  runOn(sites: Site[]): Promise<void>
  /** Asks the page scripts to report now, so a choice takes effect at once. */
  nudge(tabs: number[]): Promise<void>
  /** Wakes the worker every minute while there is something to do. */
  wake(on: boolean): Promise<void>
  show(icons: Icons): Promise<void>
  /** A page of the extension is open: replacing the extension closes it, and the browser with it when it is the only tab. */
  visible(): Promise<boolean>
  system(): Promise<'windows' | 'macos' | 'linux'>
  /**
   * Whether the person lets the extension talk to the desktop app, or null where there is none to talk to.
   * `starting`: allowed after this worker started, and only the next worker can do it.
   */
  appAccess(): Promise<'yes' | 'starting' | 'no' | null>
  /** Tells the desktop app of this computer, and says whether it answered. */
  tellApp(news: News | { type: 'hello' }): Promise<boolean>
  /** Name of the device at the server, in the browser's language. */
  deviceName(): string
}

export type Icon = 'on' | 'off' | 'problem' | 'waiting'
export interface Icons {
  all: Icon
  tabs: Map<number, Icon>
}

export type ConnectError =
  | 'address' | 'insecure' | 'permission' | 'unreachable' | 'redirect' | 'not-eclume' | 'old-server'
  | 'code' | 'token' | 'scope' | 'too-many' | 'answer-lost' | 'missing'

/** What the popup and the settings page say when something asked there was not done. */
export type UiError = ConnectError | 'no-app' | 'nothing-kept' | 'failed' | 'unreadable'

export interface CallView {
  id: string
  site: string
  title: string | null
  turns: number
  capturing: boolean
  off: boolean
  reading: Reading
}

export interface TrackView {
  id: string
  title: string | null
  startedAt: number
  turns: number
  problem: Problem | null
  stopped: boolean
  deleting: boolean
  nextAt: number
  /** The server it was read for, when it is not the connected one. */
  other: string | null
}

export interface State {
  connection: { origin: string; server: string; account: string; rejected: boolean; allowed: boolean } | null
  sites: { id: string; name: string; origins: string[]; enabled: boolean; allowed: boolean; captions: boolean }[]
  call: CallView | null
  tracks: TrackView[]
  outcomes: Outcome[]
  /** The desktop app: whether it may be told, and whether it answered last, or null when that is not known. */
  app: { allowed: boolean; found: boolean | null } | null
}

/** The first contract with meeting tracks. */
const CONTRACT = [2, 41] as const
const NO_CHOICE: SiteSettings = { enabled: false, captions: false }

export class Service {
  readonly outbox: Outbox
  private readonly db: Database
  private readonly browser: Browser
  private readonly fetch: Fetch
  private readonly now: () => number
  private queue: Promise<unknown> = Promise.resolve()
  /** Connections written by this worker: tells an attempt whether what it read before still holds. */
  private writes = 0
  private appFound: boolean | null = null
  private telling: Promise<unknown> = Promise.resolve()

  constructor(options: { db: Database; browser: Browser; fetch: Fetch; now?: () => number; beat?: () => void }) {
    this.db = options.db
    this.browser = options.browser
    this.fetch = options.fetch
    this.now = options.now ?? Date.now
    this.outbox = new Outbox({
      db: this.db,
      fetch: this.fetch,
      now: this.now,
      allowed: (origin) => this.browser.allowed([`${origin}/*`]),
      ...(options.beat && { beat: options.beat }),
    })
  }

  /** One change at a time, in the order the messages came. */
  private serial<T>(work: () => Promise<T>): Promise<T> {
    const result = this.queue.then(work)
    this.queue = result.catch(() => undefined)
    return result
  }

  private async gates(): Promise<(site: string) => Promise<(tx: Tx) => Promise<Gate>>> {
    const allowed = new Map<string, boolean>()
    for (const site of SITES) allowed.set(site.id, await this.browser.allowed(site.origins))
    return async (site) => async (tx) => {
      const settings = (await tx.setting('sites'))?.[site] ?? NO_CHOICE
      const connection = await tx.setting('connection')
      return { key: connection?.key ?? null, open: settings.enabled && allowed.get(site) === true, captions: settings.captions }
    }
  }

  private async withGate<T>(site: string, work: (tx: Tx, gate: Gate) => Promise<T>): Promise<T> {
    const gate = await (await this.gates())(site)
    return this.db.run('readwrite', async (tx) => work(tx, await gate(tx)))
  }

  /** A message of the page script. */
  async page(message: PageMessage, sender: Extract<From, { kind: 'page' }>): Promise<CallReply> {
    const page: Page = { site: sender.site.id, platform: sender.site.platform, tabId: sender.tabId, documentId: sender.documentId }
    let before: string | null = null
    const reply = await this.serial(() =>
      this.withGate<CallReply>(page.site, async (tx, gate) => {
        const now = this.now()
        before = (await callOf(tx, page))?.id ?? null
        switch (message.type) {
          case 'call/start':
            return startCall(tx, page, gate, message, now)
          case 'call/report':
            return report(tx, message.call, page, gate, message, now)
          case 'call/off': {
            // Without a call here there would be nothing to hold the choice, and the page would be read.
            const call = await callOf(tx, page)
            if (!call) await startCall(tx, page, gate, message, now)
            else if (message.choice) await turnCall(tx, call, message.choice, gate, now)
            return { state: 'gone' }
          }
          case 'call/left':
            await leaveCall(tx, page, gate, message.at, message.choice, now)
            return { state: 'gone' }
          case 'call/end':
            await endCall(tx, message.call, page, gate, message, message.at, message.choice, now)
            return { state: 'gone' }
        }
      }),
    )
    await this.after(() => this.followCalls((message.type === 'call/end' || message.type === 'call/left') && !message.sure ? before : null))
    if (message.type !== 'call/report') await this.refresh()
    else await this.icons()
    return reply
  }

  /** After a change: calls in line with the choices, scripts, icon, alarm and sending. */
  async refresh(): Promise<void> {
    await this.serial(async () => {
      const gates = await this.gates()
      await this.db.run('readwrite', async (tx) => {
        for (const call of await tx.all('calls')) await settle(tx, call, await (await gates(call.site))(tx), this.now())
      })
    })
    await this.icons()
    void this.send()
  }

  /** Tells the desktop app which calls started and ended since it was last told, whatever ended them. */
  private async followCalls(unsure: string | null = null): Promise<void> {
    const allowed = (await this.browser.appAccess()) === 'yes'
    const news = await this.serial(async () => {
      const { followed, calls } = await this.db.run('readonly', async (tx) => ({ followed: (await tx.setting('followed')) ?? [], calls: await tx.all('calls') }))
      const next = allowed ? follow(followed, calls, unsure, await this.browser.tabs(), this.now()) : { followed: [], news: [] }
      if (JSON.stringify(next.followed) !== JSON.stringify(followed)) await this.db.run('readwrite', async (tx) => tx.set('followed', next.followed))
      return next.news
    })
    // In order, and with nobody waiting: the page and the server do not depend on the app.
    for (const one of news) this.telling = this.telling.then(() => this.tell(one))
  }

  private async tell(news: Parameters<Browser['tellApp']>[0]): Promise<boolean> {
    this.appFound = await this.browser.tellApp(news).catch(() => false)
    return this.appFound
  }

  private async send(): Promise<void> {
    await this.outbox.flush().catch((error: unknown) => console.error('eclume: sending failed', error))
    await this.icons().catch(() => undefined)
  }

  /** The worker started, a minute went by, a tab closed: whatever was left behind goes on from the disk. */
  async tick(): Promise<void> {
    await this.reap()
    await this.after(() => this.followCalls())
    await this.refresh()
  }

  private async reap(): Promise<void> {
    await this.serial(async () => {
      const tabs = await this.browser.tabs()
      await this.db.run('readwrite', (tx) => reap(tx, tabs, this.now()))
    })
  }

  /** Replacing the extension now loses nothing and closes nothing: what waits to be sent is on the disk. */
  async free(): Promise<boolean> {
    await this.reap()
    if (await this.browser.visible()) return false
    return (await this.db.run('readonly', (tx) => tx.all('calls'))).length === 0
  }

  /** Resolves when sending stops; the worker is kept awake by the caller meanwhile. */
  async idle(): Promise<void> {
    await this.outbox.flush()
    await this.icons()
  }

  /** The sites or their permission changed. */
  async applySites(): Promise<void> {
    const { connection, sites } = await this.db.run('readonly', async (tx) => ({
      connection: await tx.setting('connection'),
      sites: (await tx.setting('sites')) ?? {},
    }))
    const active: Site[] = []
    for (const site of SITES) {
      if (connection && sites[site.id]?.enabled && (await this.browser.allowed(site.origins))) active.push(site)
    }
    await this.browser.runOn(active)
    await this.refresh()
    await this.nudgeCalls()
  }

  private async nudgeCalls(): Promise<void> {
    const calls = await this.db.run('readonly', (tx) => tx.all('calls'))
    await this.browser.nudge(calls.map((call) => call.tabId))
  }

  private async icons(): Promise<void> {
    const allowed = new Map<string, boolean>()
    for (const site of SITES) allowed.set(site.id, await this.browser.allowed(site.origins))
    const { calls, tracks, connection, sites } = await this.db.run('readonly', async (tx) => ({
      calls: await tx.all('calls'),
      tracks: await tx.all('tracks'),
      connection: await tx.setting('connection'),
      sites: (await tx.setting('sites')) ?? {},
    }))
    const stuck = connection?.rejected === true || tracks.some((t) => !t.deleting && (t.problem !== null || t.key !== connection?.key))
    const wanted = SITES.filter((site) => sites[site.id]?.enabled)
    const blocked = connection !== undefined && wanted.some((site) => !allowed.get(site.id))
    const all: Icon = stuck || blocked ? 'problem' : connection && wanted.length > 0 ? 'waiting' : 'off'
    const tabs = new Map<number, Icon>()
    for (const call of calls) {
      const reading: Icon = !call.capturing ? 'off' : call.reading === 'reading' ? 'on' : 'problem'
      // Whether this call is being read matters more here than a call that waits; the popup shows both.
      if (!call.asleep || call.off) tabs.set(call.tabId, reading)
    }
    await this.browser.show({ all, tabs })
    await this.browser.wake(calls.some((call) => !call.asleep) || tracks.some((t) => !t.stopped))
  }

  /** A message of the popup or the settings page. */
  async ui(message: UiMessage): Promise<State | { error: UiError } | { ok: true }> {
    switch (message.type) {
      case 'ui/state':
        return this.state(message.tabId)
      case 'ui/connect':
        return this.connect(message.address, message.code, message.token)
      case 'ui/disconnect':
        await this.setConnection(null)
        return { ok: true }
      case 'ui/app':
        await this.after(() => this.followCalls())
        if ((await this.browser.appAccess()) !== 'yes') return { ok: true }
        return (await this.tell({ type: 'hello' })) ? { ok: true } : { error: 'no-app' }
      case 'ui/site': {
        if (!SITES.some((site) => site.id === message.site)) return { ok: true }
        await this.serial(() =>
          this.db.run('readwrite', async (tx) => {
            const sites = (await tx.setting('sites')) ?? {}
            const { enabled, captions } = { ...NO_CHOICE, ...sites[message.site], ...message }
            tx.set('sites', { ...sites, [message.site]: { enabled, captions } })
          }),
        )
        await this.applySites()
        return { ok: true }
      }
      case 'ui/call': {
        const found = await this.serial(async () => {
          if (message.action === 'erase') return this.db.run('readwrite', (tx) => eraseCall(tx, message.call, this.now()))
          const call = await this.db.run('readonly', (tx) => tx.get('calls', message.call))
          if (call) await this.withGate(call.site, (tx, gate) => turnCall(tx, call, { off: message.action === 'off', at: this.now() }, gate, this.now()))
          return true
        })
        await this.after(async () => {
          await this.refresh()
          await this.nudgeCalls()
        })
        return found ? { ok: true } : { error: 'nothing-kept' }
      }
      case 'ui/track':
        await this.db.run('readwrite', (tx) => ({ retry: retryTrack, delete: deleteTrack, forget: forgetTrack })[message.action](tx, message.track))
        await this.after(() => this.refresh())
        return { ok: true }
    }
  }

  /** What follows a choice already saved: its failure is not the choice's, which must not be said unsaved. */
  private async after(work: () => Promise<void>): Promise<void> {
    await work().catch((error: unknown) => console.error('eclume:', error))
  }

  private async state(tabId: number | null): Promise<State> {
    const data = await this.db.run('readonly', async (tx) => {
      const call = (await tx.all('calls')).find((c) => c.tabId === tabId && (!c.asleep || c.off))
      return {
        connection: await tx.setting('connection'),
        sites: (await tx.setting('sites')) ?? {},
        call,
        turns: call ? (await tx.of('turns', call.id)).length : 0,
        tracks: await tx.all('tracks'),
        outcomes: await tx.all('outcomes'),
      }
    })
    const { connection, call } = data
    const access = await this.browser.appAccess()
    const view = (c: Call): CallView => ({ id: c.id, site: c.site, title: c.title, turns: data.turns, capturing: c.capturing, off: c.off, reading: c.reading })
    return {
      connection: connection
        ? { origin: connection.origin, server: connection.server, account: connection.account, rejected: connection.rejected, allowed: await this.browser.allowed([`${connection.origin}/*`]) }
        : null,
      sites: await Promise.all(
        SITES.map(async ({ id, name, origins }) => ({ id, name, origins, ...NO_CHOICE, ...data.sites[id], allowed: await this.browser.allowed(origins) })),
      ),
      call: call ? view(call) : null,
      tracks: data.tracks
        .sort((a, b) => b.startedAt - a.startedAt)
        .map((t) => ({
          id: t.id,
          title: t.title,
          startedAt: t.startedAt,
          turns: t.turns,
          problem: t.problem,
          stopped: t.stopped,
          deleting: t.deleting,
          nextAt: t.nextAt,
          other: t.key === connection?.key ? null : (t.key.split('|')[0] ?? ''),
        })),
      outcomes: data.outcomes.sort((a, b) => b.endedAt - a.endedAt),
      app: access === null ? null : { allowed: access !== 'no', found: this.appFound },
    }
  }

  /** The permission for the address was already asked by the settings page, which has the person's click. */
  private async connect(input: string, code: string, token: string): Promise<{ ok: true } | { error: ConnectError }> {
    const address = parseAddress(input)
    if ('error' in address) return { error: address.error }
    if (!(await this.browser.allowed([`${address.origin}/*`]))) return { error: 'permission' }
    const read = () => this.db.run('readonly', async (tx) => ({ origin: (await tx.setting('connection'))?.origin }))
    let before: { origin: string | undefined } | undefined
    const writes = this.writes
    try {
      before = await read()
      return await this.pair(address, code, token)
    } finally {
      // A failed attempt keeps no access, also when it failed on saving: not one address stays allowed without
      // being used. One that is in use, or may be, keeps its own: when the store cannot be read, what was read
      // before stands only if no connection was written since.
      if (!siteOf(address.origin)) {
        const now = await read().catch(() => (writes === this.writes ? before : undefined))
        if (now && now.origin !== address.origin) await this.browser.release(address.origin)
      }
    }
  }

  private async pair(address: { origin: string; code: string | null }, code: string, token: string): Promise<{ ok: true } | { error: ConnectError }> {
    const { origin } = address
    const ask = (path: string, method: 'GET' | 'POST', extra: { token?: string; body?: unknown } = {}) =>
      request(this.fetch, { origin, path, method, ...extra }, this.now())

    const server = await ask('/server', 'GET')
    if (server.kind === 'network') return { error: 'unreachable' }
    if (server.kind === 'redirect') return { error: 'redirect' }
    const contract = server.kind === 'ok' ? /^(\d+)\.(\d+)\./.exec(String(server.body['contract_version'])) : null
    if (server.kind !== 'ok' || !contract) return { error: server.kind === 'error' && server.status >= 500 ? 'unreachable' : 'not-eclume' }
    const [major, minor] = [Number(contract[1]), Number(contract[2])]
    if (major < CONTRACT[0] || (major === CONTRACT[0] && minor < CONTRACT[1])) return { error: 'old-server' }

    let secret = token.trim()
    if (!secret) {
      const pairing = code.trim() || address.code
      if (!pairing) return { error: 'missing' }
      const body = { code: pairing, device_name: this.browser.deviceName(), platform: await this.browser.system() }
      const paired = await ask('/devices/pair', 'POST', { body })
      if (paired.kind === 'error') return { error: paired.status === 429 ? 'too-many' : paired.status >= 500 ? 'unreachable' : 'code' }
      // The code works once: if the answer was lost, only a new one connects.
      if (paired.kind !== 'ok' || typeof paired.body['secret'] !== 'string') return { error: 'answer-lost' }
      secret = paired.body['secret']
    }

    let me = await ask('/me', 'GET', { token: secret })
    for (let i = 0; i < 2 && me.kind === 'network'; i += 1) me = await ask('/me', 'GET', { token: secret })
    if (me.kind !== 'ok') return { error: me.kind === 'error' && me.status < 500 ? 'token' : token.trim() ? 'unreachable' : 'answer-lost' }
    const user = (me.body['user'] ?? {}) as Record<string, unknown>
    const auth = (me.body['auth'] ?? {}) as Record<string, unknown>
    if (typeof user['id'] !== 'string') return { error: 'not-eclume' }
    if (!Array.isArray(auth['scopes']) || !auth['scopes'].includes('recordings:write')) return { error: 'scope' }
    await this.setConnection({
      key: `${origin}|${user['id']}`,
      origin,
      server: typeof server.body['name'] === 'string' ? server.body['name'] : origin,
      account: typeof user['email'] === 'string' ? user['email'] : '',
      token: secret,
      rejected: false,
    })
    return { ok: true }
  }

  private async setConnection(connection: Connection | null): Promise<void> {
    const old = await this.serial(() =>
      this.db.run('readwrite', async (tx) => {
        const before = await tx.setting('connection')
        tx.set('connection', connection)
        this.writes += 1
        for (const track of await tx.all('tracks')) {
          // What waited for a connection goes now; what a person has to decide on stays stopped.
          if (track.key === connection?.key && !track.stopped) tx.put('tracks', { ...track, problem: null, attempts: 0, nextAt: 0 })
        }
        return before
      }),
    )
    this.outbox.interrupt()
    if (old && old.origin !== connection?.origin) await this.browser.release(old.origin)
    await this.applySites()
  }
}
