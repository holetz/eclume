import { beforeEach, describe, expect, test } from 'vitest'
import { Database } from '../../src/core/db.ts'
import { Harness, ORIGIN, OTHER, type Tab } from '../harness.ts'

// The cells of the matrix of spec 806 §What a person did wins that end with the tab closed, the worker
// restarted or a request on its way. `person.test.ts` has the ones before and in a call.

const SECOND = 'eclp_second'
const ACCOUNT = 'b0000000-0000-4000-8000-000000000002'
const secret = 'Said while it was off.'
let h: Harness
let tab: Tab

beforeEach(async () => {
  h = await Harness.ready()
  tab = h.open()
})

async function inCall(text = 'Said before.', title = 'Weekly') {
  tab.page.join(title, { captions: true })
  await h.wait(5_000)
  tab.page.say('Alex Example', text)
  await h.wait(3_000)
}
const say = async (text: string) => {
  tab.page.say('Sam Sample', text)
  await h.wait(2_000)
}
const call = async () => (await h.state(tab)).call
const turn = async (action: 'on' | 'off' | 'erase') => h.ui({ type: 'ui/call', call: (await call())?.id ?? '', action })
const site = (enabled: boolean) => h.ui({ type: 'ui/site', site: h.site.id, enabled })
const withdraw = async () => {
  for (const origin of h.site.origins) h.granted.delete(origin)
  await h.service.applySites()
}
const allow = async () => {
  for (const origin of h.site.origins) h.granted.add(origin)
  await h.service.applySites()
}
const disconnect = () => h.ui({ type: 'ui/disconnect' })
const ends = () => h.server.closed.map((track) => Date.parse(track.ended_at ?? ''))
const OFF: [string, () => Promise<unknown>][] = [['the site turned off', () => site(false)], ['this call turned off', () => turn('off')], ['the permission withdrawn', withdraw]]

/** A request that never gets an answer: only giving it up ends it. */
function hang(step: string): { given: () => number } {
  const real = h.server.fetch([ORIGIN])
  let given = 0
  h.server.fetch = () => (url, init) => {
    if (!url.includes(step)) return real(url, init)
    return new Promise((_, reject) => init.signal?.addEventListener('abort', () => {
      given += 1
      reject(new DOMException('aborted', 'AbortError'))
    }))
  }
  return { given: () => given }
}

describe('tab closed', () => {
  describe.each(OFF)('after %s', (_, off) => {
    test.each([false, true])('the track ends at that moment, not when the tab closed (crashed: %s)', async (crashed) => {
      await inCall()
      const at = h.now
      await off()
      await h.wait(60_000)
      await say(secret)
      await h.closeTab(tab, { crashed })
      expect(ends()).toEqual([at])
      expect(h.sent()).toEqual(['Alex Example: Said before.'])
      expect(JSON.stringify(h.server.hits)).not.toContain(secret)
    })
  })

  test('after disconnecting: kept, not sent, and it ends when it was disconnected', async () => {
    await inCall()
    const at = h.now
    await disconnect()
    await h.wait(60_000)
    await h.closeTab(tab)
    await h.tick()
    expect(h.server.tracks.size).toBe(0)
    expect((await h.state()).tracks).toMatchObject([{ turns: 1, other: ORIGIN }])
    await h.connect()
    await h.tick(0)
    expect(ends()).toEqual([at])
  })

  test('after the token changed: sent with the new one only', async () => {
    h.server.account(SECOND)
    await inCall()
    await h.connect(SECOND)
    await h.closeTab(tab)
    expect(h.sent()).toEqual(['Alex Example: Said before.'])
    expect(new Set(h.server.hits.filter((hit) => hit.path.startsWith('/meeting')).map((hit) => hit.token))).toEqual(new Set([SECOND]))
  })

  test.each(['account', 'server'])('after the %s changed: what was read before never goes to the new one', async (what) => {
    h.server.account(SECOND, ACCOUNT)
    await inCall()
    if (what === 'server') h.origins = [OTHER]
    await h.connect(SECOND, what === 'server' ? OTHER : ORIGIN)
    await h.closeTab(tab)
    await h.tick(3_600_000)
    expect(JSON.stringify(h.server.hits)).not.toContain('Said before.')
    expect((await h.state()).tracks).toMatchObject([{ turns: 1, other: ORIGIN }])
  })

  test('after what was read was deleted: nothing of it goes', async () => {
    await inCall(secret)
    await turn('erase')
    await h.closeTab(tab)
    expect(JSON.stringify(h.server.hits)).not.toContain(secret)
    expect((await h.state()).tracks).toEqual([])
  })

  test('after a call not sent was deleted: gone here and at the server', async () => {
    h.server.fault = (hit) => (hit.step === 'part' ? 'down' : null)
    await inCall()
    await h.leave(tab)
    await h.ui({ type: 'ui/track', track: (await h.state()).tracks[0]?.id, action: 'delete' })
    await h.closeTab(tab)
    h.server.fault = null
    await h.tick(3_600_000)
    expect(h.server.tracks.size).toBe(0)
    expect((await h.state()).tracks).toEqual([])
  })
})

describe('worker restarted', () => {
  test.each([['the site', () => site(false), () => site(true)], ['this call', () => turn('off'), () => turn('on')], ['the permission', withdraw, allow]] as const)('after %s was turned off and on again: still read, in the same track', async (_, off, on) => {
    await inCall()
    await off()
    await say(secret)
    await on()
    h.restartWorker()
    await h.tick()
    await say('Said after.')
    expect(await call()).toMatchObject({ capturing: true, off: false })
    await h.leave(tab)
    expect(h.server.closed).toHaveLength(1)
    expect(h.sent()).toEqual(['Alex Example: Said before.', 'Sam Sample: Said after.'])
  })

  test('after the permission was withdrawn: still not read, and it says so', async () => {
    await inCall()
    await withdraw()
    h.restartWorker()
    await h.tick()
    await say(secret)
    expect(h.scripts).toEqual([])
    expect(h.icons.all).toBe('problem')
    expect(await call()).toMatchObject({ capturing: false, turns: 1 })
  })

  test('after the permission was refused: the site is still off and nothing is read', async () => {
    h = new Harness()
    await h.connect()
    tab = h.open()
    h.restartWorker()
    await h.service.applySites()
    await inCall(secret)
    expect(h.scripts).toEqual([])
    const { call: open, sites } = await h.state(tab)
    expect(open).toBeNull()
    expect(sites.find(({ id }) => id === h.site.id)).toMatchObject({ enabled: false, allowed: false })
  })

  test('after the token changed: the call goes on and is sent with the new one', async () => {
    h.server.account(SECOND)
    await inCall()
    await h.connect(SECOND)
    h.restartWorker()
    await say('Said after.')
    await h.leave(tab)
    expect(h.sent()).toEqual(['Alex Example: Said before.', 'Sam Sample: Said after.'])
    expect(h.server.closed).toHaveLength(1)
    expect(h.server.hits.filter((hit) => hit.path.startsWith('/meeting')).every((hit) => hit.token === SECOND)).toBe(true)
  })

  test.each(['account', 'server'])('after the %s changed: each part still goes only to its own', async (what) => {
    h.server.account(SECOND, ACCOUNT)
    await inCall()
    const other = what === 'server' ? OTHER : ORIGIN
    h.origins = [other]
    await h.connect(SECOND, other)
    h.restartWorker()
    await h.tick(1_000)
    await say('Said after.')
    await h.leave(tab)
    expect(h.sent()).toEqual(['Sam Sample: Said after.'])
    expect(JSON.stringify(h.server.hits)).not.toContain('Said before.')
    h.origins = [ORIGIN]
    await h.connect()
    await h.tick(0)
    expect(h.sent()).toEqual(['Alex Example: Said before.', 'Sam Sample: Said after.'])
  })
})

describe('captions not allowed to be turned on', () => {
  const untouched = async () => {
    await h.wait(15_000)
    // The site's own control is pressed without waiting, so the press would come a moment later.
    await new Promise((resolve) => setTimeout(resolve, 300))
    expect(tab.page.captionsOn()).toBe(false)
    expect(tab.badge).toMatchObject({ state: 'problem', reading: 'captions-off' })
  }

  test('worker restarted: untouched, and the page still says they are off', async () => {
    tab.page.join('Weekly')
    await untouched()
    h.restartWorker()
    await untouched()
  })

  test('tab closed and another opened: untouched there too', async () => {
    tab.page.join('Weekly')
    await h.wait(5_000)
    await h.closeTab(tab)
    expect(tab.page.captionsOn()).toBe(false)
    tab = h.open(2)
    tab.page.join('Weekly')
    await untouched()
  })

  test('while an earlier call is being sent: untouched', async () => {
    await inCall()
    const request = hang('/parts/')
    tab.page.leave()
    await h.wait(7_000)
    tab.page.join('Next')
    await untouched()
    // Ends the request on its way.
    await disconnect()
    expect(request.given()).toBe(1)
  })
})

describe('while sending', () => {
  test('the token changes during a request: it is given up, and the track goes whole with the new one', async () => {
    h.server.account(SECOND)
    await inCall()
    const real = h.server.fetch
    const request = hang('/parts/')
    tab.page.leave()
    await h.wait(7_000)
    h.server.fetch = real
    h.server.hits.length = 0
    await h.connect(SECOND)
    await h.tick(0)
    expect(request.given()).toBe(1)
    expect(h.sent()).toEqual(['Alex Example: Said before.'])
    expect(h.server.tracks.size).toBe(1)
    expect(h.server.hits.filter((hit) => hit.path.startsWith('/meeting')).every((hit) => hit.token === SECOND)).toBe(true)
  })

  test.each(['account', 'server', 'nothing'])('the connection changes to another %s during a request: it is given up and nothing goes there', async (what) => {
    h.server.account(SECOND, ACCOUNT)
    await inCall()
    const real = h.server.fetch
    const request = hang('/parts/')
    tab.page.leave()
    await h.wait(7_000)
    h.server.fetch = real
    h.server.hits.length = 0
    if (what === 'server') h.origins = [OTHER]
    if (what === 'nothing') await disconnect()
    else await h.connect(SECOND, what === 'server' ? OTHER : ORIGIN)
    await h.tick(3_600_000)
    expect(request.given()).toBe(1)
    expect(h.server.hits.filter((hit) => hit.path.startsWith('/meeting'))).toEqual([])
    expect((await h.state()).tracks).toMatchObject([{ turns: 1, other: ORIGIN, problem: null }])
  })
})

describe('before a call', () => {
  test.each([false, true])('the token changed, same account: the next call is read and sent with the new one only (worker restarted: %s)', async (restarted) => {
    h.server.account(SECOND)
    await h.connect(SECOND)
    if (restarted) h.restartWorker()
    h.server.hits.length = 0
    await inCall()
    expect(tab.badge?.state).toBe('on')
    await h.leave(tab)
    expect(h.sent()).toEqual(['Alex Example: Said before.'])
    expect(new Set(h.server.hits.map((hit) => hit.token))).toEqual(new Set([SECOND]))
    expect(await h.state()).toMatchObject({ connection: { rejected: false }, tracks: [] })
  })

  test.each(['account', 'server'])('the %s changed: the next call goes to the new one', async (what) => {
    h.server.account(SECOND, ACCOUNT)
    if (what === 'server') h.origins = [OTHER]
    await h.connect(SECOND, what === 'server' ? OTHER : ORIGIN)
    await inCall()
    await h.leave(tab)
    expect(h.sent()).toEqual(['Alex Example: Said before.'])
    expect([...h.server.tracks.keys()].every((key) => key.startsWith(ACCOUNT))).toBe(true)
  })
})

describe('the choice cannot be saved at once', () => {
  test('this call turned off on the page: nothing is read meanwhile, and it stays off', async () => {
    await inCall()
    h.workerFails = true
    void tab.recorder.turn(true)
    await h.wait(5_000)
    await say(secret)
    expect(tab.badge).toMatchObject({ state: 'off' })
    h.workerFails = false
    await h.wait(12_000)
    await say(secret)
    expect(await call()).toMatchObject({ off: true, turns: 1 })
    await h.leave(tab)
    expect(h.sent()).toEqual(['Alex Example: Said before.'])
  })

  test('nor before the call ended: the next one is read', async () => {
    await inCall()
    h.workerFails = true
    void tab.recorder.turn(true)
    await say(secret)
    tab.page.leave()
    await h.wait(7_000)
    h.workerFails = false
    await h.wait(2_000)
    await inCall('In the next call.', 'Next')
    await h.leave(tab)
    expect(h.sent()).toEqual(['Alex Example: Said before.', 'Alex Example: In the next call.'])
  })

  test('the start of a call whose answer was lost does not undo a choice made meanwhile', async () => {
    let answer: () => void = () => undefined
    const service = h.service
    const page = service.page.bind(service)
    let lost = true
    service.page = async (message, sender) => {
      const reply = await page(message, sender)
      if (!lost) return reply
      lost = false
      await new Promise<void>((resolve) => (answer = resolve))
      throw new Error('the answer was lost')
    }
    tab.page.join('Weekly', { captions: true })
    tab.recorder.tick()
    await new Promise((resolve) => setTimeout(resolve, 50))
    const { call: open } = (await service.ui({ type: 'ui/state', tabId: tab.id })) as { call: { id: string } }
    await service.ui({ type: 'ui/call', call: open.id, action: 'off' })
    answer()
    await h.settled()
    await h.wait(3_000)
    await say(secret)
    expect(await call()).toMatchObject({ id: open.id, off: true, turns: 0 })
  })
})

describe('every choice in a call, in every state of the rest', () => {
  const refused = { status: 401, body: { code: 'unauthorized' } }
  /** Each starts from an earlier call that is not sent, except the last one. */
  const STATES: [string, () => Promise<unknown>][] = [
    ['the server down', async () => {
      h.server.fault = () => 'down'
      await earlier()
    }],
    ['the token refused', async () => {
      h.server.fault = () => refused
      await earlier()
      expect((await h.state()).connection).toMatchObject({ rejected: true })
    }],
    ['an earlier call being sent', async () => {
      hang('/parts/')
      await earlier()
    }],
    ['the end of an earlier call just stored', async () => {
      h.workerFails = true
      await earlier()
      h.workerFails = false
    }],
    ['the worker stopped', async () => h.restartWorker()],
  ]
  const CHOICES: [string, () => Promise<unknown>][] = [...OFF, ['turned off on the page', () => tab.recorder.turn(true)], ['disconnected', disconnect]]
  const kept = async () => JSON.stringify(await new Database().run('readonly', async (tx) => [await tx.all('calls'), await tx.all('turns'), await tx.all('parts'), await tx.all('tracks')]))
  async function earlier() {
    await inCall('In an earlier call.', 'Earlier')
    tab.page.leave()
    await h.wait(7_000)
  }
  const nowhere = async () => {
    expect(await kept()).not.toContain(secret)
    expect(JSON.stringify(h.server.hits)).not.toContain(secret)
  }

  describe.each(STATES)('%s', (state, arrange) => {
    test.each(CHOICES)('%s: nothing is read after it, and what was read before is kept', async (_, choose) => {
      await arrange()
      await inCall()
      await choose()
      if (state === 'the worker stopped') h.restartWorker()
      await say(secret)
      await h.wait(12_000)
      expect(await call()).toMatchObject({ capturing: false, turns: 1 })
      await nowhere()
      // Not `h.leave`: a request that never ends would hold it.
      tab.page.leave()
      await h.wait(7_000)
      expect(await kept() + JSON.stringify(h.server.hits)).toContain('Said before.')
      await nowhere()
    })

    test('what was read deleted: gone, and it is read from then on', async () => {
      await arrange()
      await inCall(secret)
      await turn('erase')
      if (state === 'the worker stopped') h.restartWorker()
      await say('Said after.')
      expect(await call()).toMatchObject({ capturing: true, turns: 1 })
      await nowhere()
    })
  })

  test.each([['the site turned off', () => h.service.ui({ type: 'ui/site', site: h.site.id, enabled: false })], ['the permission withdrawn', withdraw], ['disconnected', () => h.service.ui({ type: 'ui/disconnect' })]] as [string, () => Promise<unknown>][])('while the call is starting, %s: nothing is kept', async (_, choose) => {
    let answer: () => void = () => undefined
    h.slow = new Promise((resolve) => (answer = resolve))
    tab.page.join('Private', { captions: true })
    h.now += 1_000
    tab.recorder.tick()
    await new Promise((resolve) => setTimeout(resolve, 40))
    await choose()
    h.slow = null
    h.now += 1_000
    tab.page.say('Sam Sample', secret)
    answer()
    await h.settled()
    await say(secret)
    expect(await call()).toMatchObject({ capturing: false, turns: 0 })
    await nowhere()
    await h.leave(tab)
    expect((await h.state()).tracks).toEqual([])
    expect(h.server.tracks.size).toBe(0)
  })

  test('the disk refuses a choice made in the popup: it is said, what is stored stays, and pressing again is enough', async () => {
    await inCall()
    const { run } = Database.prototype
    Database.prototype.run = async (mode, work) => {
      if (mode === 'readwrite') throw new Error('no space')
      return run.call(h.service['db'], mode, work as never) as never
    }
    try {
      await expect(site(false)).rejects.toThrow('no space')
      await expect(turn('off')).rejects.toThrow('no space')
      expect(await call()).toMatchObject({ off: false, capturing: true })
      expect((await h.state()).sites.find(({ id }) => id === h.site.id)).toMatchObject({ enabled: true })
    } finally {
      Database.prototype.run = run
    }
    await turn('off')
    await say(secret)
    expect(await call()).toMatchObject({ off: true, capturing: false, turns: 1 })
    await nowhere()
  })
})
