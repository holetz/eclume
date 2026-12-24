// The behaviour of e2e/extension.spec.ts over the Firefox package. What only Chromium allows there (a disk
// that refuses the worker, a browser closed and opened again, another language) is not repeated: the rules
// behind it are in the core, which the Vitest suites prove.
import { Mock, TOKEN } from '../e2e/browser.ts'
import { expect, test } from './browser.ts'

test('the package as built is granted nothing, and opens its settings when installed', async ({ extension }) => {
  const settings = await extension.settings()
  expect(await settings.text()).toContain('Not connected.')
  expect(await settings.run('return (await browser.permissions.getAll()).origins')).toEqual([])
  const call = await extension.visit()
  await call.enter('Weekly')
  await wait(2_000)
  expect(await call.signs()).toBe(0)
})

test('a call is read, kept until it ends and sent whole', async ({ extension, server }) => {
  await extension.setUp(server.origin)
  const call = await extension.visit()
  expect(await call.signs()).toBe(0)
  await call.join('Project weekly')
  await call.say('Alex Example', 'Let us')
  // A turn starts as long before it appears as its words take to say: the next one must appear later than that.
  await wait(2_000)
  await call.grow('Let us start with the schedule.')
  await call.say('Sam Sample', 'The first item is done.')
  await expect.poll(() => extension.icon()).toBe('ON')
  const popup = await extension.popup(call)
  await expect.poll(() => popup.text()).toContain('eclume is reading the captions of this call')
  await expect.poll(() => popup.text()).toContain('Captions read: 2')
  await expect.poll(() => popup.text()).toContain('Project weekly')
  expect(server.tracks.size).toBe(0)
  await call.leave()
  await expect.poll(() => server.said()).toEqual(['Alex Example: Let us start with the schedule.', 'Sam Sample: The first item is done.'])
  expect(server.closed).toMatchObject([{ platform: extension.site.platform, title: 'Project weekly', state: 'closed' }])
  await expect.poll(() => call.signs()).toBe(0)
  await expect.poll(() => popup.text()).toContain('Sent')
  await expect.poll(() => extension.icon()).toBe('')
  expect(extension.web.requests.filter((r) => JSON.stringify(r.headers).includes(TOKEN))).toEqual([])
})

test('captions are turned on when allowed, and stay off once the person turned them off', async ({ extension, server }) => {
  await extension.setUp(server.origin, { captions: true })
  const call = await extension.visit()
  await call.join('Weekly', false)
  await expect.poll(() => call.captionsOn()).toBe(true)
  await wait(1_500)
  await call.setCaptions(false)
  await expect.poll(() => extension.icon()).toBe('!')
  await extension.stopBackground()
  await wait(12_000)
  expect(await call.captionsOn()).toBe(false)
})

test('the person turns the call off on the page with a real press; a script of the page cannot', async ({ extension, server }) => {
  await extension.setUp(server.origin)
  const call = await extension.visit()
  await call.join('Weekly')
  await call.say('Alex Example', 'Said before.')
  await expect.poll(() => extension.icon()).toBe('ON')
  const found = await call.tab.run(`
    const host = document.querySelector('eclume-badge')
    host.click()
    host.dispatchEvent(new MouseEvent('click', { bubbles: true, composed: true }))
    window.postMessage({ type: 'call/off', off: true }, '*')
    window.postMessage({ type: 'ui/disconnect' }, '*')
    return { shadow: host.shadowRoot, runtime: typeof window.chrome?.runtime?.sendMessage, text: host.textContent, databases: (await indexedDB.databases()).length }`)
  expect(found).toEqual({ shadow: null, runtime: 'undefined', text: '', databases: 0 })
  await wait(1_500)
  expect(await extension.icon()).toBe('ON')

  await call.pressSign()
  await expect.poll(() => extension.icon()).toBe('OFF')
  await call.say('Sam Sample', 'Said while it was off.')
  await extension.stopBackground()
  await wait(12_000)
  expect(await extension.icon()).toBe('OFF')
  await call.leave()
  await expect.poll(() => server.said()).toEqual(['Alex Example: Said before.'])
  await expect.poll(() => extension.icon()).toBe('')
})

test('the site turned off stops the call at once and leaves no script on the next page', async ({ extension, server }) => {
  await extension.setUp(server.origin)
  const call = await extension.visit()
  await call.join('Weekly')
  await call.say('Alex Example', 'Said before.')
  await expect.poll(() => extension.icon()).toBe('ON')
  // Stored before the settings tab hides the call, whose timers Firefox then slows down.
  await wait(2_000)
  const settings = await extension.settings()
  await settings.toggle(`Read calls on ${extension.site.name}`)
  await expect.poll(() => call.signs()).toBe(0)
  await call.say('Sam Sample', 'Said while it was off.')
  await call.tab.reload()
  await expect.poll(() => server.said()).toEqual(['Alex Example: Said before.'])
  await call.enter('Another')
  await call.say('Sam Sample', 'Not read either.')
  await wait(3_000)
  expect(await call.signs()).toBe(0)
})

// Firefox ends the page script of a tab that closes, so what appeared in the last moment is not read then.
// Leaving the page in the same tab gives the script its turn.
for (const [how, pause] of [['closing the tab', 2_000], ['leaving the page right after a caption', 0]] as const) {
  test(`${how} loses neither the caption nor the end`, async ({ extension, server }) => {
    await extension.setUp(server.origin)
    const call = await extension.visit()
    await call.join('Weekly')
    await call.say('Alex Example', 'First words.')
    await wait(4_000)
    await call.say('Sam Sample', 'Last words.')
    await wait(pause)
    if (pause > 0) await call.tab.close()
    else await call.tab.leaveThePage()
    await expect.poll(() => server.said()).toEqual(['Alex Example: First words.', 'Sam Sample: Last words.'])
  })
}

test('a caption wakes a background Firefox stopped, and closing the tab then loses nothing', async ({ extension, server }) => {
  await extension.setUp(server.origin)
  const call = await extension.visit()
  await call.join('Weekly')
  await call.say('Alex Example', 'First words.')
  await wait(4_000)
  await extension.stopBackground()
  await call.say('Sam Sample', 'Last words.')
  await wait(1_000)
  await extension.stopBackground()
  await call.tab.close()
  await expect.poll(() => server.said(), { timeout: 60_000 }).toEqual(['Alex Example: First words.', 'Sam Sample: Last words.'])
})

test('a background stopped while the server is away goes on by itself when it is back', async ({ extension, server }) => {
  await extension.setUp(server.origin)
  server.fault = (hit) => (hit.step === 'complete' ? 'lost' : null)
  const call = await extension.visit()
  await call.join('Weekly')
  await call.say('Alex Example', 'Kept meanwhile.')
  await wait(4_000)
  await call.leave()
  await expect.poll(() => extension.icon()).toBe('!')
  await extension.stopBackground()
  server.fault = null
  // The alarm wakes it: nothing here touches the extension.
  await expect.poll(() => server.said(), { timeout: 75_000 }).toEqual(['Alex Example: Kept meanwhile.'])
  expect(server.tracks.size).toBe(1)
})

test('a pairing link connects, and a call that cannot be sent is shown and can be deleted', async ({ extension, server }) => {
  server.codes.set('K7Q4MX', TOKEN)
  const settings = await extension.settings()
  await settings.fill('#address', `${server.origin}/parear?codigo=K7Q4MX&ca=00`)
  await expect.poll(() => settings.run<string>(`return document.querySelector('#code').value`)).toBe('K7Q4MX')
  await settings.button('Connect')
  await expect.poll(() => settings.text()).toContain(`Connected to ${server.origin}`)
  await extension.turnOn(settings)
  server.fault = (hit) => (hit.step === 'part' ? { status: 422, body: { code: 'validation_failed' } } : null)
  const call = await extension.visit()
  await call.join('<b>Weekly</b>')
  await call.say('Alex Example', 'Hello.')
  await wait(6_000)
  await call.leave()
  await expect.poll(() => settings.text()).toContain('The server did not accept the content of this call.')
  expect(await settings.text()).toContain('<b>Weekly</b>')
  await settings.button('Delete')
  await settings.button('Delete for good?')
  await expect.poll(() => settings.text()).not.toContain('Calls not sent yet')
  await expect.poll(() => server.tracks.size).toBe(0)
})

test('a server no longer used gives its permission back, and one on another port keeps it', async ({ extension, server }) => {
  const other = await new Mock().start()
  try {
    await extension.setUp(server.origin)
    const settings = await extension.settings()
    await settings.click('details summary')
    await settings.fill('#address', other.origin)
    await settings.button('Use an access token instead')
    await settings.fill('#token', TOKEN)
    await settings.button('Connect')
    await expect.poll(() => settings.text()).toContain(`Connected to ${other.origin}`)
    expect(await settings.run('return (await browser.permissions.getAll()).origins')).toContain('http://127.0.0.1/*')
    const call = await extension.visit()
    await call.join('Weekly')
    await call.say('Alex Example', 'To the second server.')
    await wait(4_000)
    await call.leave()
    await expect.poll(() => other.said()).toEqual(['Alex Example: To the second server.'])
    await settings.button('Disconnect')
    await expect.poll(() => settings.run('return (await browser.permissions.getAll()).origins')).not.toContain('http://127.0.0.1/*')
  } finally {
    other.stop()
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
    await wait(4_000)
    await call.leave()
    await expect.poll(() => extension.icon()).toBe('!')
    expect(other.hits).toEqual([])
  } finally {
    other.stop()
  }
})

function wait(ms: number): Promise<void> {
  return new Promise((done) => setTimeout(done, ms))
}
