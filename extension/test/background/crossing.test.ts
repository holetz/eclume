import { beforeEach, describe, expect, test, vi } from 'vitest'
import { Database } from '../../src/core/db.ts'
import { Harness, ORIGIN, type Tab } from '../harness.ts'
import type { Hit, Reply } from '../server.ts'

// A person's choice that crosses with something else at the same moment: the computer asleep, an answer
// on its way, the call ending. Spec 806 §What a person did wins.

const SLEEP = 6 * 60_000
let h: Harness
let tab: Tab

beforeEach(async () => {
  h = await Harness.ready()
  tab = h.open()
})

async function inCall(text = 'Said before.') {
  tab.page.join('Weekly', { captions: true })
  await h.wait(2_000)
  tab.page.say('Alex Example', text)
  await h.wait(3_000)
}
const say = async (text: string) => {
  tab.page.say('Sam Sample', text)
  await h.wait(2_000)
}
const act = async (action: 'on' | 'off' | 'erase') => h.ui({ type: 'ui/call', call: (await h.state(tab)).call?.id ?? '', action })
const said = () => JSON.stringify(h.server.hits)

describe('the page says nothing for longer than a sleep', () => {
  test.each([false, true])('a call turned off stays off (worker restarted: %s), and the next call is read', async (restarted) => {
    await inCall()
    await act('off')
    if (restarted) h.restartWorker()
    await h.tick(SLEEP)
    if (restarted) h.restartWorker()
    await h.tick(SLEEP)
    await say('Said while it was off.')
    await h.wait(12_000)
    await say('Also while it was off.')
    expect(tab.badge).toMatchObject({ state: 'off', reason: 'call' })
    expect((await h.state(tab)).call).toMatchObject({ off: true, capturing: false, turns: 0 })
    await h.leave(tab)
    expect(h.sent()).toEqual(['Alex Example: Said before.'])
    await inCall('In the next call.')
    await h.leave(tab)
    expect(h.sent()).toEqual(['Alex Example: Said before.', 'Alex Example: In the next call.'])
    expect(said()).not.toContain('while it was off')
  })

  test('also with the page script replaced after it', async () => {
    await inCall()
    await act('off')
    await h.tick(SLEEP)
    tab.replaceScript()
    await say('Said while it was off.')
    expect(tab.badge).toMatchObject({ state: 'off', reason: 'call' })
  })

  test('a call left during the sleep ends, and its choice does not reach the next one', async () => {
    await inCall()
    await act('off')
    await h.tick(SLEEP)
    tab.page.leave()
    await h.wait(7_000)
    await inCall('In the next call.')
    expect(tab.badge?.state).toBe('on')
    await h.leave(tab)
    expect(h.sent()).toContain('Alex Example: In the next call.')
    expect((await h.state()).outcomes.filter((o) => o.result === 'nothing-read')).toEqual([])
  })

  test('a call turned on again after it is read from then on', async () => {
    await inCall()
    await act('off')
    await h.tick(SLEEP)
    await say('Said while it was off.')
    await act('on')
    await say('Said after.')
    await h.leave(tab)
    expect(h.sent()).toEqual(['Alex Example: Said before.', 'Sam Sample: Said after.'])
  })

  test('captions the person turned off are not turned on again', async () => {
    await h.allowSite({ captions: true })
    await inCall()
    tab.page.setCaptions(false)
    await h.wait(2_000)
    await h.tick(SLEEP)
    await h.wait(15_000)
    await new Promise((resolve) => setTimeout(resolve, 300))
    expect(tab.page.captionsOn()).toBe(false)
  })

  test('a call whose tab closes after it leaves nothing behind', async () => {
    await inCall()
    await h.tick(SLEEP)
    await h.closeTab(tab, { crashed: true })
    const { outcomes, tracks } = await h.state()
    expect(outcomes.map((o) => o.result)).toEqual(['sent'])
    expect(tracks).toEqual([])
    expect(h.awake).toBe(false)
  })
})

test('a call turned off and left does not turn off the one joined right after it', async () => {
  await inCall()
  await act('off')
  tab.page.leave()
  await h.wait(1_000)
  await inCall('In the next call.')
  await h.leave(tab)
  expect(h.sent()).toEqual(['Alex Example: Said before.', 'Alex Example: In the next call.'])
})

/** Every answer a request can get. With a `code` it is the server's; without one it comes from something on the way. */
const ANSWERS: [string, Reply | 'lost' | 'down' | null][] = [
  ['the right one', null],
  ['lost', 'lost'],
  ['none', 'down'],
  ['a 200 of an access portal', { status: 200, body: { login: true } }],
  ['a 204 to anything', { status: 204 }],
  ['a redirect', { status: 302 }],
  ['401', { status: 401, body: { code: 'unauthorized' } }],
  ['403', { status: 403, body: { code: 'insufficient_scope' } }],
  ['a 403 of a proxy', { status: 403 }],
  ['404', { status: 404, body: { code: 'not_found' } }],
  ['a 404 of a proxy', { status: 404 }],
  ['408', { status: 408 }],
  ['409 track_closed', { status: 409, body: { code: 'track_closed' } }],
  ['409 parts_missing', { status: 409, body: { code: 'parts_missing' } }],
  ['409 track_limit', { status: 409, body: { code: 'track_limit' } }],
  ['413', { status: 413 }],
  ['422', { status: 422, body: { code: 'validation_failed' } }],
  ['429', { status: 429, body: { code: 'rate_limited' } }],
  ['500', { status: 500, body: { code: 'internal_error' } }],
  ['a 502 of a proxy', { status: 502 }],
]

/** Whatever was refused is accepted again: the person connects again and time goes by. */
async function recovered() {
  h.server.fault = null
  await h.connect()
  for (let i = 0; i < 3; i += 1) await h.tick(7 * 3_600_000)
}

describe('a deletion crosses with the answer of a request', () => {
  for (const step of ['open', 'part', 'complete'] as const) {
    test.each(ANSWERS)(`${step} answered with %s: gone here and at the server`, async (_, reply) => {
      await inCall()
      let deleted = false
      h.server.fault = (hit) => (hit.step === step && !deleted ? reply : null)
      const real = h.server.fetch([ORIGIN])
      vi.spyOn(h.server, 'fetch').mockReturnValue(async (url, init) => {
        const answer = await real(url, init).catch((error: unknown) => error)
        if (h.server.hits.at(-1)?.step === step && !deleted) {
          deleted = true
          const { tracks } = await h.state()
          expect(tracks).toHaveLength(1)
          await h.service.ui({ type: 'ui/track', track: tracks[0]?.id ?? '', action: 'delete' })
          h.server.hits.length = 0
        }
        if (answer instanceof Error) throw answer
        return answer as Response
      })
      await h.leave(tab)
      expect(deleted).toBe(true)
      await recovered()
      expect(h.server.tracks.size).toBe(0)
      const steps: Hit['step'][] = ['open', 'part', 'complete']
      expect(h.server.hits.filter((hit) => steps.includes(hit.step))).toEqual([])
      expect((await h.state()).tracks).toEqual([])
    })
  }

  // A 204 is the server's own answer to a deletion.
  test.each(ANSWERS.filter(([name]) => name !== 'a 204 to anything'))('the deletion itself answered with %s: not forgotten here while the server has it', async (_, reply) => {
    h.server.fault = (hit) => (hit.step === 'part' ? 'down' : null)
    await inCall()
    await h.leave(tab)
    expect(h.server.tracks.size).toBe(1)
    let left = 1
    h.server.fault = (hit) => (hit.step === 'delete' && left-- > 0 ? reply : null)
    // The server that says it has no such track is believed.
    if (reply !== null && typeof reply === 'object' && reply.status === 404 && reply.body) h.server.tracks.clear()
    await h.ui({ type: 'ui/track', track: (await h.state()).tracks[0]?.id, action: 'delete' })
    await h.tick(0)
    if (h.server.tracks.size > 0) expect((await h.state()).tracks).toMatchObject([{ deleting: true, stopped: false }])
    await recovered()
    expect(h.server.tracks.size).toBe(0)
    expect((await h.state()).tracks).toEqual([])
  })

  test('a call sent again as a new one and then deleted leaves no first copy at the server', async () => {
    h.server.fault = (hit) => (hit.step === 'complete' ? { status: 409, body: { code: 'track_closed' } } : null)
    await inCall()
    await h.leave(tab)
    h.server.fault = null
    const [track] = (await h.state()).tracks
    expect(track).toMatchObject({ problem: 'closed' })
    await h.ui({ type: 'ui/track', track: track?.id, action: 'retry' })
    await h.tick(0)
    expect(h.sent()).toEqual(['Alex Example: Said before.'])
    expect(h.server.tracks.size).toBe(1)
  })
})

describe('an answer that is not the API’s', () => {
  test.each([[{ status: 403 }], [{ status: 401 }], [{ status: 409 }], [{ status: 422 }], [{ status: 400 }], [{ status: 404 }]])('%j is tried again by itself', async (reply) => {
    let left = 1
    h.server.fault = (hit) => (hit.step === 'part' && left-- > 0 ? reply : null)
    await inCall()
    await h.leave(tab)
    expect(await h.state()).toMatchObject({ connection: { rejected: false }, tracks: [{ stopped: false }] })
    await h.tick()
    expect(h.sent()).toEqual(['Alex Example: Said before.'])
  })
})

describe('"delete what was read" pressed as the call ends', () => {
  test.each(['waiting', 'half sent', 'sent'])('the track is %s: gone here and at the server', async (moment) => {
    await inCall()
    const id = (await h.state(tab)).call?.id ?? ''
    if (moment === 'waiting') h.granted.delete(`${ORIGIN}/*`)
    if (moment === 'half sent') h.server.fault = (hit) => (hit.step === 'part' ? 'down' : null)
    await h.leave(tab)
    expect(h.server.tracks.size).toBe(moment === 'waiting' ? 0 : 1)
    expect(await h.ui({ type: 'ui/call', call: id, action: 'erase' })).toEqual({ ok: true })
    await recovered()
    expect(h.server.tracks.size).toBe(0)
    expect(await h.state()).toMatchObject({ tracks: [], outcomes: [] })
  })

  test('also what the same call sent before a sleep', async () => {
    await inCall()
    const id = (await h.state(tab)).call?.id ?? ''
    await h.tick(SLEEP)
    await say('After the sleep.')
    await h.leave(tab)
    expect(h.sent()).toHaveLength(2)
    await h.ui({ type: 'ui/call', call: id, action: 'erase' })
    await recovered()
    expect(h.server.tracks.size).toBe(0)
  })

  test('with nothing of it left here it says so', async () => {
    expect(await h.ui({ type: 'ui/call', call: 'unknown', action: 'erase' })).toEqual({ error: 'nothing-kept' })
  })
})

describe('the worker cannot save for a long time', () => {
  const many = async (count: number) => {
    const shown: { remove(): void }[] = []
    for (let i = 0; i < count; i += 1) {
      // The site keeps only the last captions on the page.
      shown.push(tab.page.say(i % 2 ? 'Sam Sample' : 'Alex Example', `Sentence number ${i}.`))
      if (shown.length > 8) shown.shift()?.remove()
      h.now += 1_000
      tab.recorder.tick()
    }
    await h.settled()
  }
  const all = (count: number) => Array.from({ length: count }, (_, i) => `Sentence number ${i}.`)
  const texts = () => h.sent().map((line) => line.split(': ')[1])

  test('450 captions, longer than a sleep, are all kept once and in order', async () => {
    tab.page.join('Weekly', { captions: true })
    await h.wait(2_000)
    h.workerFails = true
    await many(450)
    expect(tab.badge?.state).toBe('problem')
    await h.tick(0)
    h.workerFails = false
    await h.wait(3_000)
    await h.leave(tab)
    expect(texts()).toEqual(all(450))
  }, 30_000)

  test('450 captions and the end of the call, and the next call waits its turn', async () => {
    tab.page.join('Weekly', { captions: true })
    await h.wait(2_000)
    h.workerFails = true
    await many(450)
    tab.page.leave()
    await h.wait(60_000)
    expect(tab.badge?.state).toBe('problem')
    tab.page.join('Next', { captions: true })
    await h.wait(2_000)
    h.workerFails = false
    await h.wait(3_000)
    tab.page.say('Alex Example', 'In the next call.')
    await h.wait(5_000)
    await h.leave(tab)
    expect(texts()).toEqual([...all(450), 'In the next call.'])
    expect(h.server.closed.map((t) => t.title)).toEqual(['Weekly', 'Next'])
  }, 30_000)

  test('450 captions read before the call was turned off are kept', async () => {
    tab.page.join('Weekly', { captions: true })
    await h.wait(2_000)
    h.workerFails = true
    await many(450)
    h.workerFails = false
    await act('off')
    await h.wait(3_000)
    await h.leave(tab)
    expect(texts()).toEqual(all(450))
  }, 30_000)
})

describe('the icon', () => {
  test('of a call says whether it is being read, also with another call not sent', async () => {
    h.server.fault = (hit) => (hit.step === 'part' ? { status: 422, body: { code: 'validation_failed' } } : null)
    await inCall()
    await h.leave(tab)
    expect(h.icons.all).toBe('problem')
    await inCall()
    expect(h.icons.tabs.get(tab.id)).toBe('on')
    await act('off')
    expect(h.icons.tabs.get(tab.id)).toBe('off')
    expect(h.icons.all).toBe('problem')
  })
})

describe('the worker no longer has the call the page is in', () => {
  /** Nothing in the extension does it: the browser cleared part of its data. */
  const lose = () => new Database().run('readwrite', async (tx) => {
    for (const call of await tx.all('calls')) tx.delete('calls', call.id)
  })

  test('turned off on the page at that moment: it is off', async () => {
    await inCall()
    await lose()
    await tab.recorder.turn(true)
    await h.settled()
    await say('Said while it was off.')
    expect((await h.state(tab)).call).toMatchObject({ off: true, capturing: false, turns: 0 })
    expect(tab.badge).toMatchObject({ state: 'off', reason: 'call' })
  })

  test('captions not handed over yet go in the new one, once', async () => {
    await inCall()
    h.workerFails = true
    await say('Said meanwhile.')
    const growing = tab.page.say('Alex Example', 'And this')
    await h.wait(2_000)
    await lose()
    h.workerFails = false
    await h.wait(5_000)
    growing.becomes('And this is the whole of it.')
    await h.wait(2_000)
    await say('Said after.')
    await h.leave(tab)
    expect(h.sent().map((line) => line.split(': ')[1])).toEqual(['Said meanwhile.', 'And this is the whole of it.', 'Said after.'])
  })
})

test('a deletion the person gave up on is forgotten here, and only a deletion can be', async () => {
  h.server.fault = (hit) => (hit.step === 'part' ? 'down' : null)
  await inCall()
  await h.leave(tab)
  const id = (await h.state()).tracks[0]?.id
  await h.ui({ type: 'ui/track', track: id, action: 'forget' })
  expect((await h.state()).tracks).toHaveLength(1)
  await h.ui({ type: 'ui/disconnect' })
  await h.ui({ type: 'ui/track', track: id, action: 'delete' })
  expect((await h.state()).tracks).toMatchObject([{ deleting: true, other: ORIGIN }])
  await h.ui({ type: 'ui/track', track: id, action: 'forget' })
  expect((await h.state()).tracks).toEqual([])
})

describe('a message that names the call of another tab', () => {
  test.each(['call/report', 'call/end'] as const)('%s: refused, and nothing of either call changes', async (type) => {
    await inCall()
    const other = h.open(2)
    other.page.join('Other', { captions: true })
    await h.wait(2_000)
    const before = (await h.state(tab)).call
    const others = (await h.state(other)).call
    expect(before?.id).not.toBe(others?.id)
    const forged = { call: before?.id ?? '', epoch: 1, turns: [{ seq: 90, name: 'Sam Sample', text: 'Not of this call.', startAt: h.now, endAt: h.now }], title: 'Forged', reading: 'no-names' as const, captionsSeen: true }
    const from = { kind: 'page' as const, site: h.site, tabId: other.id, documentId: other.documentId }
    const message = type === 'call/report' ? { type, ...forged } : { type, at: h.now, sure: true, choice: null, ...forged }
    expect(await h.service.page(message, from)).toEqual({ state: 'gone' })
    // Not even from another document of the very same tab, as a page that is already gone.
    expect(await h.service.page(message, { ...from, tabId: tab.id })).toEqual({ state: 'gone' })
    expect((await h.state(tab)).call).toEqual(before)
    expect((await h.state(other)).call).toEqual(others)
    await h.leave(tab)
    await h.leave(other)
    expect(h.sent()).toEqual(['Alex Example: Said before.'])
    expect(h.server.closed.map((track) => track.title)).not.toContain('Forged')
    expect(said()).not.toContain('Not of this call.')
  })
})
