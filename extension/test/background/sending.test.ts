import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest'
import { Database } from '../../src/core/db.ts'
import type { Turn } from '../../src/core/model.ts'
import { FakeServer, type Hit } from '../server.ts'
import { Harness, ORIGIN, OTHER } from '../harness.ts'

let h: Harness
beforeEach(async () => {
  h = await Harness.ready()
})
afterEach(() => vi.restoreAllMocks())

const page = () => ({ kind: 'page' as const, site: h.site, tabId: 5, documentId: 'doc' })
const turns = (count: number, text = (i: number) => `Sentence ${i}.`): Turn[] =>
  Array.from({ length: count }, (_, i) => ({ seq: i + 1, name: i % 2 ? 'Sam Sample' : 'Alex Example', text: text(i), startAt: h.now + i * 10, endAt: h.now + i * 10 + 5 }))

/** A call read and ended, straight through the worker. */
async function call(list: Turn[], title: string | null = 'Weekly'): Promise<void> {
  h.openTabs.set(5, undefined as never)
  const reply = await h.service.page({ type: 'call/start', joined: null, choice: null, since: null }, page())
  if (!('call' in reply)) throw new Error('not started')
  const rest = { epoch: 1, title, reading: 'reading' as const, captionsSeen: true }
  for (let i = 0; i < list.length; i += 500) await h.service.page({ type: 'call/report', call: reply.call, turns: list.slice(i, i + 500), ...rest }, page())
  h.now += Math.max(1_000, list.length * 10)
  void h.service.page({ type: 'call/end', call: reply.call, at: h.now, sure: true, choice: null, turns: [], ...rest }, page())
  await rested()
  // A slow machine can pause between requests for longer than that. A held request never ends: not waited for.
  await Promise.race([h.service.idle(), new Promise((resolve) => setTimeout(resolve, 5_000))])
}
/** Lets everything that can go on go on, when the worker may be stopped for good. */
async function rested(activity = () => h.server.hits.length): Promise<void> {
  for (let before = -1; before !== activity(); ) {
    before = activity()
    await new Promise((resolve) => setTimeout(resolve, 80))
  }
}
const said = () => h.server.closed.flatMap((t) => FakeServer.turns(t).map((turn) => turn.text))
const tracks = async () => (await h.state()).tracks
const once = (step: Hit['step'], fault: NonNullable<ReturnType<NonNullable<FakeServer['fault']>>>) => {
  let left = 1
  h.server.fault = (hit) => (hit.step === step && left-- > 0 ? fault : null)
}

describe('the answer is lost', () => {
  test.each(['open', 'part', 'complete'] as const)('of %s: sent again, once at the server', async (step) => {
    once(step, 'lost')
    await call(turns(3))
    expect(await tracks()).toMatchObject([{ problem: 'network' }])
    await h.tick()
    expect(h.server.tracks.size).toBe(1)
    expect(said()).toHaveLength(3)
    expect(await tracks()).toEqual([])
    expect(h.awake).toBe(false)
  })
})

describe('the worker is stopped', () => {
  test('after each answer and before each request: one whole track at the end', async () => {
    for (const moment of ['before', 'after'] as const) {
      for (const at of [0, 1, 2, 3]) {
        h = await Harness.ready()
        h.server.hits.length = 0
        h.server.fault = () => {
          if (h.server.hits.length - 1 !== at) return null
          h.server.fault = null
          h.restartWorker()
          return moment === 'before' ? 'down' : null
        }
        await call(turns(1_500))
        await vi.waitFor(() => expect(h.server.fault).toBeNull())
        await h.tick()
        expect(h.server.tracks.size, `${moment} ${at}`).toBe(1)
        expect(said(), `${moment} ${at}`).toHaveLength(1_500)
        expect(await tracks()).toEqual([])
      }
    }
  }, 30_000)

  test('between any two writes to the disk: nothing lost, nothing twice', async () => {
    const run = Database.prototype.run
    for (let at = 0, stopped = true; stopped; at += 1) {
      h = await Harness.ready()
      let count = 0
      stopped = false
      const list = turns(3)
      h.openTabs.set(5, undefined as never)
      const reply = await h.service.page({ type: 'call/start', joined: null, choice: null, since: null }, page())
      const spy = vi.spyOn(Database.prototype, 'run').mockImplementation(async function (this: Database, mode, work) {
        const result = await run.call(this, mode, work as never)
        if (count++ === at) {
          stopped = true
          return new Promise<never>(() => undefined)
        }
        return result as never
      })
      const end = { type: 'call/end' as const, call: 'call' in reply ? reply.call : '', at: h.now + 100, sure: true, choice: null, turns: list, epoch: 1, title: 'Weekly', reading: 'reading' as const, captionsSeen: true }
      h.now += 1_000
      void h.service.page(end, page())
      await rested(() => count)
      spy.mockRestore()
      h.restartWorker()
      h.openTabs.clear()
      // The page script had no answer, so it sends the end again.
      await h.service.page(end, page())
      await h.tick()
      expect(h.server.tracks.size, `stopped after write ${at}`).toBe(1)
      expect(said(), `stopped after write ${at}`).toHaveLength(3)
      expect(await tracks()).toEqual([])
    }
  }, 30_000)

  test('with the browser closed in a call: the call ends where it was last read, and goes when it opens', async () => {
    const tab = h.open()
    tab.page.join('Weekly', { captions: true })
    await h.wait(2_000)
    tab.page.say('Alex Example', 'Before the crash.')
    await h.wait(3_000)
    h.openTabs.clear()
    h.restartWorker()
    await h.tick(8 * 3_600_000)
    expect(said()).toEqual(['Before the crash.'])
    const [track] = h.server.closed
    expect(Date.parse(track?.ended_at ?? '') - Date.parse(track?.started_at ?? '')).toBeLessThan(10_000)
  })

  test('a tab closed a moment after a caption: the caption is in the track', async () => {
    const tab = h.open()
    tab.page.join('Weekly', { captions: true })
    await h.wait(2_000)
    tab.page.say('Alex Example', 'The last words.')
    await h.closeTab(tab)
    expect(said()).toEqual(['The last words.'])
  })

  test('a page silent for longer than a sleep: what it read meanwhile goes in a new track', async () => {
    const tab = h.open()
    tab.page.join('Weekly', { captions: true })
    await h.wait(2_000)
    tab.page.say('Alex Example', 'Before the sleep.')
    await h.wait(2_000)
    await h.tick(6 * 60_000)
    tab.page.say('Sam Sample', 'After the sleep.')
    await h.wait(3_000)
    await h.leave(tab)
    expect(said().sort()).toEqual(['After the sleep.', 'Before the sleep.'])
  })
})

describe('the worker answers late', () => {
  let answer: () => void
  beforeEach(() => {
    h.slow = null
  })
  const hold = () => (h.slow = new Promise((resolve) => (answer = resolve)))
  const look = (tab: ReturnType<Harness['open']>, ms: number) => {
    h.now += ms
    tab.recorder.tick()
  }

  test('a caption that grows while it is being stored is stored again', async () => {
    const tab = h.open()
    tab.page.join('Weekly', { captions: true })
    await h.wait(2_000)
    hold()
    const caption = tab.page.say('Alex Example', 'It was')
    look(tab, 1_000)
    await rested()
    caption.becomes('It was still growing.')
    look(tab, 1_000)
    h.slow = null
    answer()
    await h.leave(tab)
    expect(said()).toEqual(['It was still growing.'])
  })

  test('a call left before the first answer ends too', async () => {
    const tab = h.open()
    hold()
    tab.page.join('Weekly', { captions: true })
    look(tab, 1_000)
    await rested()
    tab.page.leave()
    look(tab, 1_000)
    look(tab, 6_000)
    h.slow = null
    answer()
    await h.settled()
    expect((await h.state(tab)).call).toBeNull()
  })
})

describe('the worker cannot save', () => {
  test('the page keeps the captions, says so, and hands them over when it can', async () => {
    const tab = h.open()
    tab.page.join('Weekly', { captions: true })
    await h.wait(2_000)
    h.workerFails = true
    tab.page.say('Alex Example', 'Not saved yet.')
    await h.wait(3_000)
    expect(tab.badge?.state).toBe('problem')
    h.workerFails = false
    await h.wait(2_000)
    expect(tab.badge?.state).toBe('on')
    await h.leave(tab)
    expect(said()).toEqual(['Not saved yet.'])
  })
})

test('two flushes at once send each request once', async () => {
  h.server.fault = () => 'down'
  await call(turns(1_500))
  h.server.fault = null
  h.server.hits.length = 0
  h.now += 3_600_000
  await Promise.all([h.service.idle(), h.service.idle(), h.service.tick(), h.service.idle()])
  await rested()
  expect(h.server.steps()).toEqual(['open', 'part', 'part', 'complete'])
})

test('two workers at once, as while the extension is updated: one track', async () => {
  h.server.fault = () => 'down'
  await call(turns(1_500))
  h.server.fault = null
  h.now += 3_600_000
  await Promise.all([h.service.idle(), h.worker().idle()])
  expect(h.server.steps().filter((step) => step === 'complete').length).toBeGreaterThan(1)
  expect(h.server.tracks.size).toBe(1)
  expect(said()).toHaveLength(1_500)
})

test('disconnected in one worker while another is sending: nothing more goes out', async () => {
  h.server.fault = () => 'down'
  await call(turns(1_500))
  h.now += 3_600_000
  const updated = h.worker()
  let left: Promise<unknown> | null = null
  h.server.fault = (hit) => {
    if (hit.step === 'open') left = updated.ui({ type: 'ui/disconnect' })
    return null
  }
  const real = h.server.fetch([ORIGIN])
  h.server.fetch = () => async (url, init) => {
    const answer = await real(url, init)
    await left
    return answer
  }
  h.server.hits.length = 0
  await h.service.idle()
  expect(h.server.steps()).toEqual(['open'])
  expect(await tracks()).toHaveLength(1)
})

describe('the server refuses', () => {
  test('down: waits longer each time, says so, and sends when it is back', async () => {
    h.server.fault = () => 'down'
    await call(turns(3))
    expect(h.icons.all).toBe('problem')
    expect(h.awake).toBe(true)
    h.server.hits.length = 0
    for (let i = 0; i < 120; i += 1) {
      h.now += 60_000
      await h.service.idle()
    }
    // Two hours: 30 s, 1, 2, 4, 8, 16 min and then every 30.
    expect(h.server.hits.length).toBeGreaterThan(5)
    expect(h.server.hits.length).toBeLessThan(12)
    h.server.fault = null
    await h.tick(1_800_000)
    expect(said()).toHaveLength(3)
    expect(h.icons.all).toBe('waiting')
  })

  test.each([401, 403])('%i: stops, keeps, says to connect again, and goes with the new token', async (status) => {
    h.server.fault = (hit) => (hit.step === 'part' ? { status, body: { code: 'unauthorized' } } : null)
    await call(turns(3))
    expect(await h.state()).toMatchObject({ connection: { rejected: true }, tracks: [{ problem: 'rejected' }] })
    h.server.hits.length = 0
    await h.tick(3_600_000)
    expect(h.server.hits).toEqual([])
    h.server.fault = null
    h.server.account('eclp_renewed')
    await h.connect('eclp_renewed')
    await h.tick(0)
    expect(said()).toHaveLength(3)
  })

  test('404 in the middle: the track is sent from the start', async () => {
    let gone = true
    h.server.fault = (hit) => {
      if (hit.step === 'complete' && gone) {
        gone = false
        h.server.tracks.clear()
      }
      return null
    }
    await call(turns(1_500))
    await h.tick()
    expect(said()).toHaveLength(1_500)
  })

  test('409 parts_missing: the parts are sent again', async () => {
    let lose = true
    h.server.fault = (hit) => {
      if (hit.step === 'complete' && lose) {
        lose = false
        for (const track of h.server.tracks.values()) track.parts.delete(1)
      }
      return null
    }
    await call(turns(1_500))
    await h.tick()
    expect(said()).toHaveLength(1_500)
  })

  test('409 track_closed: stopped and shown; trying again puts it in the place of what is there', async () => {
    once('part', { status: 409, body: { code: 'track_closed' } })
    await call(turns(3))
    h.server.fault = null
    await h.tick(3_600_000)
    expect(said()).toEqual([])
    const [track] = await tracks()
    expect(track).toMatchObject({ problem: 'closed', stopped: true })
    await h.ui({ type: 'ui/track', track: track?.id, action: 'retry' })
    await h.tick(0)
    expect(said()).toHaveLength(3)
    expect([...h.server.tracks.values()]).toEqual(h.server.closed)
    expect(h.server.closed).toHaveLength(1)
  })

  test('409 track_limit: shown, the others go on, and it is tried again hours later', async () => {
    let full = true
    h.server.fault = (hit) => (full && hit.step === 'open' && (hit.body as { title: string }).title === 'Full' ? { status: 409, body: { code: 'track_limit' } } : null)
    await call(turns(1), 'Full')
    await call(turns(1), 'Fits')
    expect(h.server.closed.map((t) => t.title)).toEqual(['Fits'])
    expect(await tracks()).toMatchObject([{ title: 'Full', problem: 'track_limit', stopped: false }])
    full = false
    await h.tick(7 * 3_600_000)
    expect(await tracks()).toEqual([])
  })

  test('413: the same turns in smaller parts', async () => {
    h.server.bodyLimit = 60_000
    await call(turns(1_500, (i) => `${i} ${'x'.repeat(200)}`))
    await h.tick(0)
    expect(said()).toHaveLength(1_500)
    expect(h.server.closed[0]?.parts.size).toBeGreaterThan(5)
  })

  test('413 of a proxy, which says nothing else: also in smaller parts', async () => {
    h.server.fault = (hit) => (hit.step === 'part' && JSON.stringify(hit.body).length > 100_000 ? { status: 413 } : null)
    await call(turns(1_500, () => 'x'.repeat(150)))
    expect(said()).toHaveLength(1_500)
    expect(h.server.closed).toHaveLength(1)
  })

  test('413 however small: stopped and shown, never dropped', async () => {
    h.server.bodyLimit = 200
    await call(turns(500))
    expect(await tracks()).toMatchObject([{ problem: 'too_large', stopped: true, turns: 500 }])
    expect(h.icons.all).toBe('problem')
    h.server.bodyLimit = 1024 * 1024
    await h.ui({ type: 'ui/track', track: (await tracks())[0]?.id, action: 'retry' })
    await h.tick(0)
    expect(said()).toHaveLength(500)
  })

  test('422: stopped and shown, the others go on, and it can be tried again', async () => {
    h.server.fault = (hit) => (hit.step === 'open' && (hit.body as { title: string }).title === 'Odd' ? { status: 422, body: { code: 'validation_failed' } } : null)
    await call(turns(1), 'Odd')
    await call(turns(1), 'Fine')
    expect(h.server.closed.map((t) => t.title)).toEqual(['Fine'])
    const [track] = await tracks()
    expect(track).toMatchObject({ problem: 'refused', stopped: true })
    h.server.fault = null
    await h.ui({ type: 'ui/track', track: track?.id, action: 'retry' })
    await h.tick(0)
    expect(h.server.closed).toHaveLength(2)
  })

  test('429: waits as long as the server says', async () => {
    once('part', { status: 429, body: { code: 'rate_limited' }, headers: { 'Retry-After': '600' } })
    await call(turns(3))
    h.server.hits.length = 0
    await h.tick(500_000)
    expect(h.server.hits).toEqual([])
    await h.tick(110_000)
    expect(said()).toHaveLength(3)
  })

  test.each([
    ['503', { status: 503 }],
    ['a page of the network that answers 200', { status: 200, body: { login: true } }],
    ['a redirect', { status: 302 }],
  ])('%s: tried again, and nothing is taken as confirmed', async (_, reply) => {
    for (const step of ['open', 'part', 'complete'] as const) {
      h.server.tracks.clear()
      once(step, reply)
      await call(turns(3))
      expect(await tracks(), step).toMatchObject([{ stopped: false }])
      await h.tick()
      expect(said(), step).toHaveLength(3)
    }
  })
})

describe('a deletion the server keeps failing', () => {
  const FAILURES: [string, ReturnType<NonNullable<FakeServer['fault']>>][] = [
    ['no answer', 'down'],
    ['500', { status: 500, body: { code: 'internal_error' } }],
    ['429', { status: 429, body: { code: 'rate_limited' }, headers: { 'Retry-After': '600' } }],
    ['409', { status: 409, body: { code: 'conflict' } }],
    ['a 502 of a proxy', { status: 502 }],
    ['a 403 of a proxy', { status: 403 }],
    ['a 405 of a proxy', { status: 405 }],
    ['a redirect', { status: 302 }],
    ['a 200 of an access portal', { status: 200, body: { login: true } }],
  ]

  /** Three calls that waited for the server, the oldest deleted after part of it was there. */
  async function waiting() {
    h.server.fault = (hit) => (hit.step === 'part' ? 'down' : null)
    await call(turns(1), 'Deleted')
    h.server.fault = () => 'down'
    await call(turns(1), 'First')
    await call(turns(1), 'Second')
    await h.ui({ type: 'ui/track', track: (await tracks()).find((track) => track.title === 'Deleted')?.id, action: 'delete' })
    h.now += 3_600_000
  }

  test.each(FAILURES)('with %s: every call that waits goes in the same turn, and the deletion waits longer each time', async (_, reply) => {
    await waiting()
    h.server.fault = (hit) => (hit.step === 'delete' ? reply : null)
    h.server.hits.length = 0
    await h.tick(0)
    expect(h.server.steps()[0]).toBe('delete')
    expect(h.server.closed.map((t) => t.title)).toEqual(['First', 'Second'])
    expect(await tracks()).toMatchObject([{ title: 'Deleted', deleting: true, stopped: false }])
    for (let i = 0; i < 8; i += 1) await h.tick(1_800_000)
    h.server.hits.length = 0
    for (let i = 0; i < 120; i += 1) {
      h.now += 60_000
      await h.service.idle()
    }
    // Two hours at 30 minutes each.
    expect(h.server.steps().every((step) => step === 'delete')).toBe(true)
    expect(h.server.hits.length).toBeGreaterThan(1)
    expect(h.server.hits.length).toBeLessThan(6)
    h.server.fault = null
    await h.tick(1_800_000)
    expect(await tracks()).toEqual([])
    expect(h.server.tracks.size).toBe(2)
  })

  test('with the whole server away: one more request finds that out, and everything waits', async () => {
    await waiting()
    h.server.hits.length = 0
    await h.tick(0)
    expect(h.server.steps()).toEqual(['delete', 'open'])
    expect(await tracks()).toHaveLength(3)
    h.server.fault = null
    await h.tick(1_800_000)
    expect(h.server.closed.map((t) => t.title)).toEqual(['First', 'Second'])
    expect(await tracks()).toEqual([])
  })

  test.each([401, 403])('because the token is refused (%i): nothing else goes with that token', async (status) => {
    h.server.fault = (hit) => (hit.step === 'part' ? 'down' : null)
    await call(turns(1), 'Deleted')
    await call(turns(1), 'Waiting')
    h.server.fault = (hit) => (hit.step === 'delete' ? { status, body: { code: 'unauthorized' } } : null)
    const deleted = (await tracks()).find((track) => track.title === 'Deleted')
    h.now += 3_600_000
    h.server.hits.length = 0
    await h.ui({ type: 'ui/track', track: deleted?.id, action: 'delete' })
    await rested()
    expect(h.server.steps()).toEqual(['delete'])
    expect((await h.state()).connection).toMatchObject({ rejected: true })
    h.server.fault = null
    await h.connect()
    await h.tick(0)
    expect(h.server.closed.map((t) => t.title)).toEqual(['Waiting'])
    expect(h.server.tracks.size).toBe(1)
  })
})

describe('limits', () => {
  test('20,001 turns: two tracks, nothing lost', async () => {
    await call(turns(20_001))
    await rested()
    await h.service.idle()
    expect(h.server.closed.map((t) => FakeServer.turns(t).length).sort()).toEqual([1, 20_000])
  }, 30_000)

  test('text, name and title longer than a field, and characters the server cannot store', async () => {
    const list = turns(1, () => 'long '.repeat(1_000))
    await call([{ ...list[0] as Turn, name: 'N'.repeat(400) }], `T${'\u{1F600}'.repeat(400)}`)
    const [track] = h.server.closed
    expect(Array.from(track?.title ?? '')).toHaveLength(300)
    expect(FakeServer.turns(track as never)).toHaveLength(3)
    h.openTabs.clear()
    const tab = h.open()
    tab.page.join('Odd', { captions: true })
    tab.page.say('Alex\u0000 Example', 'Nul \u0000 and half \ud83d')
    await h.wait(3_000)
    await h.leave(tab)
    expect(h.sent()).toContain('Alex Example: Nul and half \ufffd')
  })
})

test('a call with neither title nor captions is not sent, and is said', async () => {
  await call([], null)
  expect(h.server.tracks.size).toBe(0)
  expect((await h.state()).outcomes).toMatchObject([{ result: 'nothing-read' }])
})

describe('connecting', () => {
  const connect = (over: object) => h.ui({ type: 'ui/connect', address: ORIGIN, code: '', token: '', ...over })
  beforeEach(async () => {
    await h.ui({ type: 'ui/disconnect' })
    h.granted.add(`${ORIGIN}/*`)
    h.server.fault = null
  })

  test('with a pairing code, alone or in the link', async () => {
    for (const over of [{ code: 'k7q-4mx' }, { address: `${ORIGIN}/parear?codigo=K7Q4MX` }]) {
      h.server.codes.set('K7Q4MX', 'eclp_first')
      expect(await connect(over)).toEqual({ ok: true })
      expect((await h.state()).connection).toMatchObject({ origin: ORIGIN, rejected: false, allowed: true })
    }
  })

  test('the token never leaves the worker', async () => {
    await connect({ token: 'eclp_first' })
    expect(JSON.stringify(await h.state())).not.toContain('eclp_first')
    const tab = h.open()
    const replies: unknown[] = []
    const real = h.service.page.bind(h.service)
    vi.spyOn(h.service, 'page').mockImplementation(async (message, from) => {
      const reply = await real(message, from)
      replies.push(reply)
      return reply
    })
    tab.page.join('Weekly', { captions: true })
    await h.wait(2_000)
    await h.leave(tab)
    expect(replies.length).toBeGreaterThan(1)
    expect(JSON.stringify(replies)).not.toContain('eclp')
    expect(JSON.stringify(replies)).not.toContain(ORIGIN)
  })

  test.each([
    ['address', () => undefined, { address: 'nope nope' }],
    ['insecure', () => undefined, { address: 'http://eclume.example.com' }],
    ['permission', () => h.granted.clear(), { token: 'eclp_first' }],
    ['unreachable', () => (h.server.fault = () => 'down'), { token: 'eclp_first' }],
    ['redirect', () => (h.server.fault = () => ({ status: 301 })), { token: 'eclp_first' }],
    ['not-eclume', () => (h.server.fault = () => ({ status: 200, body: { hello: 1 } })), { token: 'eclp_first' }],
    ['old-server', () => (h.server.contract = '2.40.0'), { token: 'eclp_first' }],
    ['missing', () => undefined, {}],
    ['code', () => undefined, { code: 'WRONG1' }],
    ['too-many', () => (h.server.fault = (hit) => (hit.step === 'pair' ? { status: 429 } : null)), { code: 'K7Q4MX' }],
    ['answer-lost', () => (h.server.fault = (hit) => (hit.step === 'pair' ? 'lost' : null)), { code: 'K7Q4MX' }],
    ['token', () => undefined, { token: 'eclp_unknown' }],
    ['scope', () => h.server.account('eclp_reader', undefined, ['recordings:read']), { token: 'eclp_reader' }],
  ] as [string, () => unknown, object][])('%s', async (error, arrange, over) => {
    arrange()
    expect(await connect(over)).toEqual({ error })
    expect((await h.state()).connection).toBeNull()
  })

  test('a failed attempt leaves the connection there was', async () => {
    await connect({ token: 'eclp_first' })
    expect(await connect({ token: 'eclp_unknown' })).toEqual({ error: 'token' })
    expect((await h.state()).connection).toMatchObject({ rejected: false })
    expect(h.granted.has(`${ORIGIN}/*`)).toBe(true)
  })

  describe('the connection could not be saved', () => {
    const { run } = Database.prototype
    /** The disk still says what it has, and takes nothing. */
    const full = () => vi.spyOn(Database.prototype, 'run').mockImplementation(function (this: Database, mode, work) {
      return mode === 'readwrite' ? Promise.reject(new Error('no space')) : (run.call(this, mode, work as never) as never)
    })

    test('the permission of the new address is given back, and the connection there was stays', async () => {
      await connect({ token: 'eclp_first' })
      h.origins = [ORIGIN, OTHER]
      const disk = full()
      await expect(h.connect('eclp_first', OTHER)).rejects.toThrow('no space')
      disk.mockRestore()
      expect(h.granted.has(`${OTHER}/*`)).toBe(false)
      expect(h.granted.has(`${ORIGIN}/*`)).toBe(true)
      expect((await h.state()).connection).toMatchObject({ origin: ORIGIN, allowed: true })
    })

    test('also with no connection before it', async () => {
      const disk = full()
      await expect(h.connect()).rejects.toThrow('no space')
      disk.mockRestore()
      expect(h.granted.has(`${ORIGIN}/*`)).toBe(false)
      expect((await h.state()).connection).toBeNull()
    })

    test('the address already in use, or of a site, keeps its permission, also when the disk stops answering', async () => {
      await connect({ token: 'eclp_first' })
      await h.allowSite()
      for (const address of [ORIGIN, new URL(h.site.origins[0] as string).origin]) {
        h.origins = [ORIGIN, address]
        let reads = 0
        const disk = vi.spyOn(Database.prototype, 'run').mockImplementation(function (this: Database, mode, work) {
          reads += 1
          return mode === 'readwrite' || reads > 1 ? Promise.reject(new Error('no space')) : (run.call(this, mode, work as never) as never)
        })
        await expect(h.connect('eclp_first', address)).rejects.toThrow('no space')
        disk.mockRestore()
        expect(h.granted.has(`${address}/*`)).toBe(true)
      }
      expect((await h.state()).connection).toMatchObject({ origin: ORIGIN, allowed: true })
    })
  })

  describe('the store cannot be read', () => {
    const { run } = Database.prototype
    /** The disk takes nothing and answers only the reads `answers` names, counted from the first. */
    const unreadable = (answers: (read: number) => boolean) => {
      let reads = 0
      return vi.spyOn(Database.prototype, 'run').mockImplementation(function (this: Database, mode, work) {
        return mode === 'readonly' && answers((reads += 1)) ? (run.call(this, mode, work as never) as never) : Promise.reject(new Error('unreadable'))
      })
    }

    test('neither before the attempt nor after it: the address may be the one in use, and keeps its permission', async () => {
      await connect({ token: 'eclp_first' })
      h.origins = [ORIGIN, OTHER]
      for (const address of [ORIGIN, OTHER]) {
        const disk = unreadable(() => false)
        await expect(h.connect('eclp_first', address)).rejects.toThrow('unreadable')
        disk.mockRestore()
        expect(h.granted.has(`${address}/*`)).toBe(true)
      }
    })

    test('before the attempt only: the read after it tells whether the address is in use', async () => {
      await connect({ token: 'eclp_first' })
      h.origins = [ORIGIN, OTHER]
      for (const [address, kept] of [[ORIGIN, true], [OTHER, false]] as const) {
        const disk = unreadable((read) => read > 1)
        await expect(h.connect('eclp_first', address)).rejects.toThrow('unreadable')
        disk.mockRestore()
        expect(h.granted.has(`${address}/*`)).toBe(kept)
      }
    })

    test('after the attempt only: an address not in use before it gives its permission back', async () => {
      await connect({ token: 'eclp_first' })
      h.origins = [ORIGIN, OTHER]
      const disk = unreadable((read) => read === 1)
      await expect(h.connect('eclp_first', OTHER)).rejects.toThrow('unreadable')
      disk.mockRestore()
      expect(h.granted.has(`${OTHER}/*`)).toBe(false)
      expect(h.granted.has(`${ORIGIN}/*`)).toBe(true)
    })

    test('once the new address is saved: it keeps its permission', async () => {
      await connect({ token: 'eclp_first' })
      h.origins = [ORIGIN, OTHER]
      let saved = false
      const disk = vi.spyOn(Database.prototype, 'run').mockImplementation(async function (this: Database, mode, work) {
        if (saved) throw new Error('unreadable')
        const result = await run.call(this, mode, work as never)
        saved = mode === 'readwrite'
        return result as never
      })
      await expect(h.connect('eclp_first', OTHER)).rejects.toThrow('unreadable')
      disk.mockRestore()
      expect(h.granted.has(`${OTHER}/*`)).toBe(true)
      expect((await h.state()).connection).toMatchObject({ origin: OTHER })
    })
  })

  test('an address saved while an attempt on it was failing keeps its permission', async () => {
    let fail = () => {}
    const held = new Promise<void>((resolve) => (fail = resolve))
    const server = h.server.fetch.bind(h.server)
    vi.spyOn(h.server, 'fetch').mockImplementation((origins) => async (url, init) => {
      if (JSON.stringify(init).includes('eclp_unknown')) await held
      return server(origins)(url, init)
    })
    const failing = h.connect('eclp_unknown')
    expect(await h.connect()).toEqual({ ok: true })
    fail()
    expect(await failing).toEqual({ error: 'token' })
    expect((await h.state()).connection).toMatchObject({ origin: ORIGIN, allowed: true })
  })

  describe('while an attempt is failing', () => {
    /** Starts an attempt that fails only when told to, after what the test does meanwhile. */
    const held = (origin: string) => {
      let fail = () => {}
      const wait = new Promise<void>((resolve) => (fail = resolve))
      const server = h.server.fetch.bind(h.server)
      vi.spyOn(h.server, 'fetch').mockImplementation((origins) => async (url, init) => {
        if (JSON.stringify(init).includes('eclp_unknown')) await wait
        return server(origins)(url, init)
      })
      const attempt = h.connect('eclp_unknown', origin)
      return async () => {
        fail()
        expect(await attempt).toEqual({ error: 'token' })
      }
    }
    const unreadable = () => vi.spyOn(Database.prototype, 'run').mockRejectedValue(new Error('unreadable'))
    beforeEach(async () => {
      await connect({ token: 'eclp_first' })
      h.origins = [ORIGIN, OTHER]
    })

    test('its address is saved, and the store cannot be read after it: the permission stays', async () => {
      const fail = held(OTHER)
      expect(await h.connect('eclp_first', OTHER)).toEqual({ ok: true })
      const disk = unreadable()
      await fail()
      disk.mockRestore()
      expect(h.granted.has(`${OTHER}/*`)).toBe(true)
    })

    test('the address in use before it is replaced: it is given back', async () => {
      const fail = held(ORIGIN)
      expect(await h.connect('eclp_first', OTHER)).toEqual({ ok: true })
      // Saving the other address gave it back; the person allows it again before this attempt ends.
      h.granted.add(`${ORIGIN}/*`)
      await fail()
      expect(h.granted.has(`${ORIGIN}/*`)).toBe(false)
      expect(h.granted.has(`${OTHER}/*`)).toBe(true)
    })
  })

  test('the new address counts as saved before the old one is given back', async () => {
    await connect({ token: 'eclp_first' })
    h.origins = [ORIGIN, OTHER]
    let disk: { mockRestore(): void } | undefined
    vi.spyOn(h.granted, 'delete').mockImplementationOnce(() => {
      disk = vi.spyOn(Database.prototype, 'run').mockRejectedValue(new Error('unreadable'))
      throw new Error('not given back')
    })
    await expect(h.connect('eclp_first', OTHER)).rejects.toThrow('not given back')
    disk?.mockRestore()
    expect(h.granted.has(`${OTHER}/*`)).toBe(true)
  })

  test('a failed attempt keeps no permission for its address', async () => {
    expect(await h.connect('eclp_unknown', OTHER)).toEqual({ error: 'unreachable' })
    expect(h.granted.has(`${OTHER}/*`)).toBe(false)
    expect(await h.connect('eclp_unknown')).toEqual({ error: 'token' })
    expect(h.granted.has(`${ORIGIN}/*`)).toBe(false)
    // The address of a site typed by mistake: what the person allowed for the site stays.
    await h.allowSite()
    const address = new URL(h.site.origins[0] as string).origin
    expect(await h.connect('eclp_unknown', address)).toEqual({ error: 'unreachable' })
    expect(h.granted.has(`${address}/*`)).toBe(true)
  })
})
