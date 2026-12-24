import { execFileSync } from 'node:child_process'
import { mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { createServer } from 'node:https'
import type { AddressInfo } from 'node:net'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { Extension, Mock, TOKEN, expect, test } from './browser.ts'

test('a call is read, kept until it ends and sent whole', async ({ extension, server }) => {
  await extension.setUp(server.origin)
  const call = await extension.visit()
  await expect(call.badge).toHaveCount(0)
  await call.join('Project weekly')
  await expect(call.badge).toBeVisible()
  await call.say('Alex Example', 'Let us')
  // A turn starts as long before it appears as its words take to say: the next one must appear later than that.
  await call.page.waitForTimeout(2_000)
  await call.grow('Let us start with the schedule.')
  await call.say('Sam Sample', 'The first item is done.')
  await expect.poll(() => extension.icon(call)).toBe('ON')
  const popup = await extension.popup(call)
  await expect(popup.getByText('eclume is reading the captions of this call')).toBeVisible()
  await expect(popup.getByText('Captions read: 2')).toBeVisible()
  await expect(popup.getByText('Project weekly')).toBeVisible()
  expect(server.tracks.size).toBe(0)
  await call.leave()
  await expect.poll(() => server.said()).toEqual(['Alex Example: Let us start with the schedule.', 'Sam Sample: The first item is done.'])
  expect(server.closed).toMatchObject([{ platform: extension.site.platform, title: 'Project weekly', state: 'closed' }])
  await expect(call.badge).toHaveCount(0)
  await expect(popup.getByText('Sent', { exact: false }).last()).toBeVisible()
  await expect.poll(() => extension.icon(call)).toBe('')
  // Nothing went anywhere but to the site's own page and the server.
  expect(extension.outside.filter((r) => new URL(r.url).origin !== extension.home)).toEqual([])
  expect(extension.outside.filter((r) => JSON.stringify(r.headers).includes(TOKEN))).toEqual([])
})

test('captions are turned on when allowed, and stay off once the person turned them off', async ({ extension, server }) => {
  await extension.setUp(server.origin, { captions: true })
  const call = await extension.visit()
  await call.join('Weekly', false)
  await expect.poll(() => call.captionsOn()).toBe(true)
  await call.page.waitForTimeout(1_500)
  await call.page.evaluate(() => (window as unknown as { site: { setCaptions(on: boolean): void } }).site.setCaptions(false))
  await expect.poll(() => extension.icon(call)).toBe('!')
  await extension.stopWorker()
  await call.page.waitForTimeout(12_000)
  expect(await call.captionsOn()).toBe(false)
})

test('the person turns the call off on the page with a real press; a script of the page cannot', async ({ extension, server }) => {
  await extension.setUp(server.origin)
  const call = await extension.visit()
  await call.join('Weekly')
  await call.say('Alex Example', 'Said before.')
  await expect.poll(() => extension.icon(call)).toBe('ON')
  const found = await call.page.evaluate(async () => {
    const host = document.querySelector('eclume-badge') as HTMLElement
    host.click()
    host.dispatchEvent(new MouseEvent('click', { bubbles: true, composed: true }))
    window.postMessage({ type: 'call/off', off: true }, '*')
    window.postMessage({ type: 'ui/disconnect' }, '*')
    const { chrome: page } = window as unknown as { chrome?: { runtime?: { sendMessage?: unknown } } }
    return { shadow: host.shadowRoot, runtime: typeof page?.runtime?.sendMessage, text: host.textContent, databases: (await indexedDB.databases()).length }
  })
  expect(found).toEqual({ shadow: null, runtime: 'undefined', text: '', databases: 0 })
  await call.page.waitForTimeout(1_500)
  expect(await extension.icon(call)).toBe('ON')

  await call.pressSign()
  await expect.poll(() => extension.icon(call)).toBe('OFF')
  await call.say('Sam Sample', 'Said while it was off.')
  await extension.stopWorker()
  await call.page.waitForTimeout(12_000)
  expect(await extension.icon(call)).toBe('OFF')
  await call.leave()
  await expect.poll(() => server.said()).toEqual(['Alex Example: Said before.'])
  await expect.poll(() => extension.icon(call)).toBe('')
})

test('a call turned off on the page before its start could be saved is never read, and the next one is', async ({ extension, server }) => {
  await extension.setUp(server.origin)
  const call = await extension.visit()
  await extension.breakStorage(true)
  await call.join('Private')
  await expect(call.badge).toBeVisible()
  await call.pressSign()
  await call.say('Sam Sample', 'Said while it was off.')
  await call.page.waitForTimeout(3_000)
  await extension.breakStorage(false)
  await expect.poll(() => extension.icon(call)).toBe('OFF')
  await extension.stopWorker()
  await call.page.waitForTimeout(12_000)
  expect(await extension.icon(call)).toBe('OFF')
  await call.leave()
  await expect.poll(() => extension.icon(call)).toBe('')
  await call.join('Next')
  await call.say('Alex Example', 'In the next call.')
  await call.page.waitForTimeout(6_000)
  await call.leave()
  await expect.poll(() => server.said()).toEqual(['Alex Example: In the next call.'])
  expect(JSON.stringify(server.hits)).not.toContain('Said while it was off.')
  expect(server.closed.map((track) => track.title)).toEqual(['Next'])
})

test('a site that could not be turned off is shown as still read, with the choice not saved', async ({ extension, server }) => {
  await extension.setUp(server.origin)
  const settings = await extension.settings()
  const box = settings.getByLabel(`Read calls on ${extension.site.name}`)
  await expect(box).toBeChecked()
  await extension.breakStorage(true)
  await box.click()
  await expect(settings.getByText('Not saved: you turned this off, and it is still on.')).toBeVisible()
  await expect(box).toBeChecked()
  await extension.breakStorage(false)
  await settings.getByRole('button', { name: 'Try again' }).click()
  await expect(box).not.toBeChecked()
  await expect(settings.getByText('Not saved', { exact: false })).toHaveCount(0)
})

test('the site turned off stops the call at once and leaves no script on the next page', async ({ extension, server }) => {
  await extension.setUp(server.origin)
  const call = await extension.visit()
  await call.join('Weekly')
  await call.say('Alex Example', 'Said before.')
  await expect.poll(() => extension.icon(call)).toBe('ON')
  const settings = await extension.settings()
  await settings.getByLabel(`Read calls on ${extension.site.name}`).click()
  await expect(call.badge).toHaveCount(0)
  await call.say('Sam Sample', 'Said while it was off.')
  await call.page.reload()
  await expect.poll(() => server.said()).toEqual(['Alex Example: Said before.'])
  await call.join('Another')
  await call.say('Sam Sample', 'Not read either.')
  await call.page.waitForTimeout(3_000)
  await expect(call.badge).toHaveCount(0)
})

test('a tab closed right after a caption loses neither the caption nor the end', async ({ extension, server }) => {
  await extension.setUp(server.origin)
  const call = await extension.visit()
  await call.join('Weekly')
  await call.say('Alex Example', 'First words.')
  await call.page.waitForTimeout(4_000)
  await call.say('Sam Sample', 'Last words.')
  await call.page.close({ runBeforeUnload: true })
  await expect.poll(() => server.said()).toEqual(['Alex Example: First words.', 'Sam Sample: Last words.'])
})

test('a caption wakes a worker the browser stopped, and closing the tab then loses nothing', async ({ extension, server }) => {
  await extension.setUp(server.origin)
  const call = await extension.visit()
  await call.join('Weekly')
  await call.say('Alex Example', 'First words.')
  await call.page.waitForTimeout(4_000)
  await extension.stopWorker()
  await call.say('Sam Sample', 'Last words.')
  await call.page.waitForTimeout(1_000)
  await extension.stopWorker()
  await call.page.close({ runBeforeUnload: true })
  await expect.poll(() => server.said(), { timeout: 60_000 }).toEqual(['Alex Example: First words.', 'Sam Sample: Last words.'])
})

test('a worker stopped while the server is away goes on by itself when it is back', async ({ extension, server }) => {
  await extension.setUp(server.origin)
  server.fault = (hit) => (hit.step === 'complete' ? 'lost' : null)
  const call = await extension.visit()
  await call.join('Weekly')
  await call.say('Alex Example', 'Kept meanwhile.')
  await call.page.waitForTimeout(4_000)
  await call.leave()
  await expect.poll(() => extension.icon(call)).toBe('!')
  await extension.stopWorker()
  server.fault = null
  // The alarm wakes it: nothing here touches the extension.
  await expect.poll(() => server.said(), { timeout: 75_000 }).toEqual(['Alex Example: Kept meanwhile.'])
  expect(server.tracks.size).toBe(1)
})

test('the browser closed with a call open and another not sent: both go when it opens again', async ({ extension, server }) => {
  await extension.setUp(server.origin)
  server.fault = () => 'down'
  const call = await extension.visit()
  await call.join('First')
  await call.say('Alex Example', 'In the first.')
  await call.page.waitForTimeout(4_000)
  await call.leave()
  await expect.poll(() => extension.icon(call)).toBe('!')
  await call.join('Second')
  await call.say('Sam Sample', 'In the second.')
  // A title counts after it stayed for three seconds.
  await call.page.waitForTimeout(6_000)
  await extension.close()
  server.fault = null
  await extension.open()
  await expect.poll(() => server.said().sort(), { timeout: 75_000 }).toEqual(['Alex Example: In the first.', 'Sam Sample: In the second.'])
  expect(server.closed.map((track) => track.title).sort()).toEqual(['First', 'Second'])
})

test('a pairing link connects, and a call that cannot be sent is shown and can be deleted', async ({ extension, server }) => {
  server.codes.set('K7Q4MX', TOKEN)
  const settings = await extension.settings()
  await settings.getByLabel('Server address or pairing link').fill(`${server.origin}/parear?codigo=K7Q4MX&ca=00`)
  await expect(settings.getByLabel('Pairing code')).toHaveValue('K7Q4MX')
  await settings.getByRole('button', { name: 'Connect', exact: true }).click()
  await expect(settings.getByText(`Connected to ${server.origin}`)).toBeVisible()
  await settings.getByLabel(`Read calls on ${extension.site.name}`).click()
  // The box is checked at the press; a tab opened before the page script is registered is read too late.
  const worker = await extension.worker()
  await expect.poll(() => worker.evaluate(async () => (await chrome.scripting.getRegisteredContentScripts()).length)).toBeGreaterThan(0)
  server.fault = (hit) => (hit.step === 'part' ? { status: 422, body: { code: 'validation_failed' } } : null)
  const call = await extension.visit()
  await call.join('<b>Weekly</b>')
  await call.say('Alex Example', 'Hello.')
  await call.page.waitForTimeout(6_000)
  await call.leave()
  await expect(settings.getByText('The server did not accept the content of this call.')).toBeVisible()
  await expect(settings.getByText('<b>Weekly</b>')).toBeVisible()
  await settings.getByRole('button', { name: 'Delete', exact: true }).click()
  await settings.getByRole('button', { name: 'Delete for good?' }).click()
  await expect(settings.getByText('Calls not sent yet')).toHaveCount(0)
  await expect.poll(() => server.tracks.size).toBe(0)
})

test('a server whose certificate the browser does not trust is said clearly', async ({ extension }) => {
  const folder = mkdtempSync(join(tmpdir(), 'eclume-ca-'))
  execFileSync('openssl', ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1', '-keyout', join(folder, 'key.pem'), '-out', join(folder, 'cert.pem')], { stdio: 'ignore' })
  let hits = 0
  const secure = createServer({ key: readFileSync(join(folder, 'key.pem')), cert: readFileSync(join(folder, 'cert.pem')) }, (_, response) => {
    hits += 1
    response.end('{}')
  })
  await new Promise<void>((resolve) => secure.listen(0, '127.0.0.1', resolve))
  try {
    const settings = await extension.settings()
    await settings.getByLabel('Server address or pairing link').fill(`https://127.0.0.1:${(secure.address() as AddressInfo).port}`)
    await settings.getByLabel('Pairing code').fill('K7Q4MX')
    await settings.getByRole('button', { name: 'Connect', exact: true }).click()
    await expect(settings.getByRole('alert')).toContainText('this browser does not trust its certificate')
    await expect(settings.getByRole('button', { name: 'Open the server in a tab' })).toBeVisible()
    expect(hits).toBe(0)
  } finally {
    secure.close()
    rmSync(folder, { recursive: true, force: true })
  }
})

test('a redirect never carries the token to another address', async ({ extension, server }) => {
  const other = await new Mock().start()
  try {
    await extension.setUp(server.origin)
    server.fault = (hit) => ({ status: 307, headers: { Location: `${other.origin}/api/v1${hit.path}` } })
    const call = await extension.visit()
    await call.join('Weekly')
    await call.say('Alex Example', 'Hello.')
    await call.page.waitForTimeout(4_000)
    await call.leave()
    await expect.poll(() => extension.icon(call)).toBe('!')
    const settings = await extension.settings()
    await settings.getByText('Connect to another server or renew the connection').click()
    await settings.getByLabel('Server address or pairing link').fill(server.origin)
    await settings.getByLabel('Pairing code').fill('K7Q4MX')
    await settings.getByRole('button', { name: 'Connect', exact: true }).click()
    await expect(settings.getByRole('alert')).toContainText('sends the browser to another one')
    expect(other.hits).toEqual([])
  } finally {
    other.stop()
  }
})

test('the package as built is granted nothing, and opens its settings when installed', async ({ site }) => {
  const extension = await Extension.launch(site, { granted: false, language: 'pt_BR' })
  try {
    const worker = await extension.worker()
    await expect.poll(() => extension.context.pages().some((page) => page.url().endsWith('/settings.html'))).toBe(true)
    expect(await worker.evaluate(async () => (await chrome.permissions.getAll()).origins)).toEqual([])
    const settings = await extension.settings()
    await expect(settings.getByText('Não conectado.')).toBeVisible()
    const call = await extension.visit()
    await call.join('Weekly')
    await call.page.waitForTimeout(2_000)
    await expect(call.badge).toHaveCount(0)
  } finally {
    await extension.dispose()
  }
})

test('the settings page has its texts when the browser returns no translations', async ({ extension }) => {
  const page = await extension.context.newPage()
  // The cause, forced: right after the install the browser can answer every text with an empty string.
  await page.addInitScript(() => {
    chrome.i18n.getMessage = () => ''
  })
  await page.goto(await extension.url('settings.html'))
  expect(await page.evaluate(() => chrome.i18n.getMessage('connect'))).toBe('')
  await expect(page.getByRole('heading', { name: 'Server', exact: true })).toBeVisible()
  await expect(page.getByLabel('Server address or pairing link')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Connect', exact: true })).toBeVisible()
  await expect(page.getByText('Not connected', { exact: false })).toBeVisible()
})
