// What the desktop app relies on, on Linux: a package signed on the computer and named in the browser's own
// folder is installed, updated with its data and taken out, with nobody asked. Chromium only does it with a screen.
import { type ChildProcess, spawn } from 'node:child_process'
import { generateKeyPairSync } from 'node:crypto'
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { type BrowserContext, chromium, expect, test } from '@playwright/test'
import { strFromU8, strToU8, unzipSync, zipSync } from 'fflate'
import { crx } from './crx.ts'

test.skip(process.platform !== 'linux', 'the other systems install only from the store')

const { privateKey } = generateKeyPairSync('ec', { namedCurve: 'prime256v1' })
let profile = ''
let folder = ''
let screen: ChildProcess
let display = ''
let id = ''

test.beforeAll(async () => {
  profile = mkdtempSync(join(tmpdir(), 'eclume-external-'))
  folder = join(profile, 'External Extensions')
  screen = spawn('Xvfb', ['-displayfd', '3', '-screen', '0', '1280x900x24', '-nolisten', 'tcp'], { stdio: ['ignore', 'ignore', 'ignore', 'pipe'] })
  display = await new Promise((resolve, reject) => {
    screen.once('error', reject)
    screen.stdio[3]?.once('data', (number: Buffer) => resolve(`:${number.toString().trim()}`))
  })
})
test.afterAll(() => {
  screen.kill()
  rmSync(profile, { recursive: true, force: true, maxRetries: 5 })
})

/** The built package as this version, where the app puts it. */
function offer(version: string): void {
  const files = unzipSync(new Uint8Array(readFileSync('dist/eclume-extension.zip')))
  const manifest = JSON.parse(strFromU8(files['manifest.json'] as Uint8Array)) as object
  const signed = crx(zipSync({ ...files, 'manifest.json': strToU8(JSON.stringify({ ...manifest, version })) }), privateKey)
  id = signed.id
  mkdirSync(folder, { recursive: true })
  const path = join(folder, 'eclume-extension.crx')
  writeFileSync(path, signed.file)
  writeFileSync(join(folder, `${id}.json`), JSON.stringify({ external_crx: path, external_version: version }))
}

// Only the virtual screen: with a Wayland session the browser would open on the person's own.
const env = () => ({ PATH: process.env['PATH'] ?? '', HOME: profile, DISPLAY: display })

/** The version the browser has installed, from its own record: it takes seconds to write it. */
function installed(): string | undefined {
  try {
    const { extensions } = JSON.parse(readFileSync(join(profile, 'Default/Preferences'), 'utf8')) as { extensions?: { settings?: Record<string, { manifest?: { version: string } }> } }
    return extensions?.settings?.[id]?.manifest?.version
  } catch {
    return undefined
  }
}

/** One start of the browser with nothing attached: a debugger on the worker brings Chromium down when the worker reloads. */
async function start(version: string): Promise<void> {
  const args = ['--ozone-platform=x11', '--no-sandbox', '--no-first-run', '--password-store=basic', `--user-data-dir=${profile}`, 'about:blank']
  const browser = spawn(chromium.executablePath(), args, { stdio: 'ignore', env: env() })
  const gone = new Promise((resolve) => browser.once('exit', resolve))
  try {
    await expect.poll(installed).toBe(version)
    expect(browser.exitCode).toBeNull()
  } finally {
    browser.kill()
    await gone
  }
}

async function browsing(work: (context: BrowserContext) => Promise<void>): Promise<void> {
  const context = await chromium.launchPersistentContext(profile, {
    channel: 'chromium',
    headless: false,
    args: ['--ozone-platform=x11'],
    // With either of these the browser reads no External Extensions.
    ignoreDefaultArgs: ['--disable-extensions', '--disable-default-apps'],
    env: env(),
  })
  await work(context).finally(() => context.close())
}

/** What the installed copy keeps. */
async function kept(context: BrowserContext): Promise<{ version: string; connection: unknown; waiting: number }> {
  const page = await context.newPage()
  await page.goto(`chrome-extension://${id}/settings.html`)
  return page.evaluate(async () => {
    const db = await new Promise<IDBDatabase>((resolve, reject) => {
      const request = indexedDB.open('eclume', 1)
      request.onsuccess = () => resolve(request.result)
      request.onerror = () => reject(request.error)
    })
    const read = <T>(store: string, ask: (rows: IDBObjectStore) => IDBRequest<T>) =>
      new Promise<T>((resolve) => {
        const request = ask(db.transaction(store).objectStore(store))
        request.onsuccess = () => resolve(request.result)
      })
    const connection = ((await read('settings', (rows) => rows.get('connection'))) as { origin?: string } | undefined)?.origin
    return { version: chrome.runtime.getManifest().version, connection, waiting: await read('tracks', (rows) => rows.count()) }
  })
}

test('is installed, updated with its connection and its calls, and taken out', async () => {
  offer('1.0.0')
  await start('1.0.0')
  await browsing(async (context) => {
    expect(await kept(context)).toEqual({ version: '1.0.0', connection: undefined, waiting: 0 })
    await context.pages().at(-1)?.evaluate(async () => {
      const key = 'https://eclume.example.com|1'
      const now = Date.now()
      const connection = { key, origin: 'https://eclume.example.com', server: 'eclume', account: 'person@example.com', token: 'eclp_browser', rejected: false }
      const track = {
        id: 'track', call: 'call', uuid: crypto.randomUUID(), key, platform: 'teams', title: 'Weekly', startedAt: now - 60_000, endedAt: now, parts: 0, turns: 0,
        started: false, opened: false, confirmed: 0, partBytes: 1_000, attempts: 0, nextAt: 0, problem: null, stopped: false, deleting: false,
      }
      await new Promise<void>((resolve, reject) => {
        const request = indexedDB.open('eclume', 1)
        request.onsuccess = () => {
          const tx = request.result.transaction(['settings', 'tracks'], 'readwrite')
          tx.objectStore('settings').put(connection, 'connection')
          tx.objectStore('tracks').put(track)
          tx.oncomplete = () => (request.result.close(), resolve())
          tx.onerror = () => reject(tx.error)
        }
      })
    })
    // An open page of the extension, brought back at the next start, would hold the update.
    await context.newPage()
    for (const page of context.pages()) if (page.url().includes(id)) await page.close()
  })

  offer('1.0.1')
  await start('1.0.1')
  await browsing(async (context) => {
    expect(await kept(context)).toEqual({ version: '1.0.1', connection: 'https://eclume.example.com', waiting: 1 })
  })

  rmSync(join(folder, `${id}.json`))
  await browsing(async (context) => {
    const page = await context.newPage()
    const opens = () => page.goto(`chrome-extension://${id}/settings.html`).then(() => true, () => false)
    await expect.poll(opens).toBe(false)
  })
})
