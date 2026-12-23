import { beforeEach, describe, expect, test } from 'vitest'
import { Harness, OTHER, ORIGIN, type Tab } from '../harness.ts'

// The matrix of spec 806 §What a person did wins: each choice, before a call, in it, with the tab closed,
// with the worker restarted and while sending.

let h: Harness
let tab: Tab
const secret = 'Said while it was off.'

/** In a call with one caption read. */
async function inCall(text = 'Said before.') {
  tab.page.join('Weekly', { captions: true })
  await h.wait(2_000)
  tab.page.say('Alex Example', text)
  await h.wait(3_000)
}
const say = async (text: string, name = 'Sam Sample') => {
  tab.page.say(name, text)
  await h.wait(2_000)
}
const call = async () => (await h.state(tab)).call
const callId = async () => (await call())?.id ?? ''
const site = (enabled: boolean) => h.ui({ type: 'ui/site', site: h.site.id, enabled })
const turn = async (action: 'on' | 'off' | 'erase') => h.ui({ type: 'ui/call', call: await callId(), action })

beforeEach(async () => {
  h = await Harness.ready()
  tab = h.open()
})

describe('site turned off', () => {
  test('before a call: no script runs there and nothing is read', async () => {
    await site(false)
    expect(h.scripts).toEqual([])
    await inCall(secret)
    expect(await call()).toBeNull()
    expect(tab.badge).toBeNull()
    await h.leave(tab)
    expect(h.server.tracks.size).toBe(0)
  })

  test('in a call: it stops at once, and what was read before is sent when the call ends', async () => {
    await inCall()
    await site(false)
    expect(h.icons.tabs.get(tab.id)).toBe('off')
    await say(secret)
    expect(h.server.tracks.size).toBe(0)
    await h.leave(tab)
    expect(h.sent()).toEqual(['Alex Example: Said before.'])
    const [track] = h.server.closed
    expect(Date.parse(track?.ended_at ?? '') - Date.parse(track?.started_at ?? '')).toBe(4_000)
  })

  test('tab closed: the track ends when it was turned off', async () => {
    await inCall()
    await site(false)
    await say(secret)
    await h.closeTab(tab)
    expect(h.sent()).toEqual(['Alex Example: Said before.'])
  })

  test('worker restarted: still off', async () => {
    await inCall()
    await site(false)
    h.restartWorker()
    await h.tick()
    await say(secret)
    expect(await call()).toMatchObject({ capturing: false, turns: 1 })
    expect(h.scripts).toEqual([])
  })

  test('while sending: calls already ended still go', async () => {
    h.server.fault = (hit) => (hit.step === 'part' ? 'down' : null)
    await inCall()
    await h.leave(tab)
    await site(false)
    h.server.fault = null
    await h.tick()
    expect(h.sent()).toEqual(['Alex Example: Said before.'])
  })
})

describe('this call turned off', () => {
  test('it stops at once, says so, and the next call is read again', async () => {
    await inCall()
    await turn('off')
    expect(tab.badge).toMatchObject({ state: 'off', reason: 'call' })
    await say(secret)
    await h.leave(tab)
    await inCall('In the next call.')
    await h.leave(tab)
    expect(h.sent()).toEqual(['Alex Example: Said before.', 'Alex Example: In the next call.'])
  })

  test('from the button on the page too', async () => {
    await inCall()
    await tab.recorder.turn(true)
    await say(secret)
    expect(tab.badge?.state).toBe('off')
    await tab.recorder.turn(false)
    await h.settled()
    await say('Said after.')
    await h.leave(tab)
    expect(h.sent()).toEqual(['Alex Example: Said before.', 'Sam Sample: Said after.'])
  })

  test('worker restarted, page script replaced, site turned off and on: still off for this call', async () => {
    await inCall()
    await turn('off')
    h.restartWorker()
    tab.replaceScript()
    await say(secret)
    await site(false)
    await site(true)
    await say(secret)
    expect(await call()).toMatchObject({ off: true, capturing: false, turns: 1 })
    await h.closeTab(tab)
    expect(h.sent()).toEqual(['Alex Example: Said before.'])
  })

  test('off before anything was said: nothing is sent', async () => {
    tab.page.join('Private', { captions: true })
    await h.wait(5_000)
    await turn('off')
    await say(secret)
    await h.leave(tab)
    expect(h.server.tracks.size).toBe(0)
    expect((await h.state()).outcomes).toEqual([])
  })

  test('a report that crossed with the choice keeps only what was said before it', async () => {
    await inCall()
    const id = await callId()
    await h.service.ui({ type: 'ui/call', call: id, action: 'off' })
    const page = { kind: 'page' as const, site: h.site, tabId: tab.id, documentId: tab.documentId }
    const late = { seq: 9, name: 'Sam Sample', text: secret, startAt: h.now + 10, endAt: h.now + 20 }
    const before = { seq: 8, name: 'Sam Sample', text: 'Just before.', startAt: h.now - 20, endAt: h.now - 10 }
    await h.service.page({ type: 'call/report', call: id, epoch: 1, turns: [before, late], title: 'Other', reading: 'reading', captionsSeen: true }, page)
    await h.leave(tab)
    expect(h.sent()).toEqual(['Alex Example: Said before.', 'Sam Sample: Just before.'])
    expect(h.server.closed[0]?.title).toBe('Weekly')
  })
})

describe('turned on again', () => {
  test('a report from before the choice brings nothing said while it was off', async () => {
    await inCall()
    const id = await callId()
    await turn('off')
    h.now += 5_000
    const late = { seq: 9, name: 'Sam Sample', text: secret, startAt: h.now - 10, endAt: h.now }
    h.now += 5_000
    await h.service.ui({ type: 'ui/call', call: id, action: 'on' })
    const page = { kind: 'page' as const, site: h.site, tabId: tab.id, documentId: tab.documentId }
    await h.service.page({ type: 'call/report', call: id, epoch: 1, turns: [late], title: null, reading: 'reading', captionsSeen: true }, page)
    await h.leave(tab)
    expect(h.sent()).toEqual(['Alex Example: Said before.'])
  })

  test('the same track goes on, and what was said meanwhile is never read, even if still on the page', async () => {
    await inCall()
    await turn('off')
    await say(secret)
    await turn('on')
    await h.wait(2_000)
    await say('Said after.')
    await h.leave(tab)
    expect(h.server.closed).toHaveLength(1)
    expect(h.sent()).toEqual(['Alex Example: Said before.', 'Sam Sample: Said after.'])
  })

  test('also when the page script was replaced in between', async () => {
    await inCall()
    await turn('off')
    await say(secret)
    await turn('on')
    tab.replaceScript()
    await h.wait(2_000)
    await say('Said after.')
    tab.replaceScript()
    await say('And later.')
    await h.leave(tab)
    expect(h.sent()).toEqual(['Alex Example: Said before.', 'Sam Sample: Said after.', 'Sam Sample: And later.'])
  })

  test('the site turned on in the middle of a call: read from then on', async () => {
    await site(false)
    tab.page.join('Weekly', { captions: true })
    await say(secret)
    await site(true)
    await h.wait(11_000)
    await say('Said after.')
    await h.leave(tab)
    expect(h.sent()).toEqual(['Sam Sample: Said after.'])
  })
})

describe('permission', () => {
  test('withdrawn in the browser: it stops, keeps what was read, and says it has a problem', async () => {
    await inCall()
    for (const origin of h.site.origins) h.granted.delete(origin)
    await h.service.applySites()
    await say(secret)
    expect(h.icons.all).toBe('problem')
    expect(await call()).toMatchObject({ capturing: false, turns: 1 })
    await h.leave(tab)
    expect(h.sent()).toEqual(['Alex Example: Said before.'])
  })

  test('never given: the site is not read even if it is marked as on', async () => {
    for (const origin of h.site.origins) h.granted.delete(origin)
    await site(true)
    expect(h.scripts).toEqual([])
    await inCall(secret)
    expect(await call()).toBeNull()
  })

  test('for the server withdrawn while sending: kept, shown and sent after connecting again', async () => {
    await inCall()
    h.granted.delete(`${ORIGIN}/*`)
    await h.leave(tab)
    expect(h.server.tracks.size).toBe(0)
    expect((await h.state()).tracks).toMatchObject([{ problem: 'permission' }])
    await h.connect()
    await h.tick(0)
    expect(h.sent()).toEqual(['Alex Example: Said before.'])
  })
})

describe('disconnected', () => {
  test('before a call nothing is read', async () => {
    await h.ui({ type: 'ui/disconnect' })
    await inCall(secret)
    expect(await call()).toBeNull()
    expect(h.granted.has(`${ORIGIN}/*`)).toBe(false)
  })

  test('in a call: it stops, keeps and does not send, also after a restart, until connected again', async () => {
    await inCall()
    await h.ui({ type: 'ui/disconnect' })
    expect(tab.badge).toMatchObject({ state: 'off', reason: 'disconnected' })
    await say(secret)
    h.restartWorker()
    await h.leave(tab)
    await h.tick()
    expect(h.server.tracks.size).toBe(0)
    expect((await h.state()).tracks).toMatchObject([{ other: ORIGIN, turns: 1 }])
    await h.connect()
    await h.tick(0)
    expect(h.sent()).toEqual(['Alex Example: Said before.'])
  })

  test('while sending: nothing more goes out', async () => {
    let sent = 0
    h.server.fault = (hit) => {
      if (hit.step === 'open') void h.service.ui({ type: 'ui/disconnect' })
      sent += 1
      return null
    }
    await inCall()
    sent = 0
    await h.leave(tab)
    await h.tick()
    expect(sent).toBeLessThanOrEqual(2)
    expect(h.server.closed).toEqual([])
    expect((await h.state()).tracks).toHaveLength(1)
  })
})

describe('connection changed', () => {
  const second = 'eclp_second'
  test('another token of the same account: the same track goes on and is sent with it', async () => {
    h.server.account(second)
    await inCall()
    await h.connect(second)
    await say('Said after.')
    h.server.accounts.delete('eclp_first')
    await h.leave(tab)
    expect(h.server.closed).toHaveLength(1)
    expect(h.sent()).toEqual(['Alex Example: Said before.', 'Sam Sample: Said after.'])
    expect(h.server.hits.filter((hit) => hit.path.startsWith('/meeting')).every((hit) => hit.token === second)).toBe(true)
  })

  test('another account: each part of the call goes only to the one it was read for', async () => {
    h.server.account(second, 'b0000000-0000-4000-8000-000000000002')
    await inCall()
    await h.connect(second)
    await say('Said after.')
    await h.leave(tab)
    expect(h.sent()).toEqual(['Sam Sample: Said after.'])
    expect((await h.state()).tracks).toMatchObject([{ other: ORIGIN, turns: 1 }])
    await h.connect()
    await h.tick(0)
    expect([...h.server.tracks.keys()].map((key) => key[0]).sort()).toEqual(['a', 'b'])
    expect(h.sent()).toEqual(['Alex Example: Said before.', 'Sam Sample: Said after.'])
  })

  test('another account in a call that was turned off: it stays off', async () => {
    h.server.account(second, 'b0000000-0000-4000-8000-000000000002')
    await inCall()
    await turn('off')
    await h.connect(second)
    await say(secret)
    expect(await call()).toMatchObject({ off: true, capturing: false, turns: 0 })
    await h.leave(tab)
    expect(h.server.tracks.size).toBe(0)
  })

  test('another server while sending: nothing of the old calls goes to the new one', async () => {
    h.server.fault = () => 'down'
    await inCall()
    await h.leave(tab)
    h.server.fault = null
    h.origins = [OTHER]
    await h.connect(undefined, OTHER)
    await h.tick(3_600_000)
    expect(h.server.tracks.size).toBe(0)
    expect((await h.state()).tracks).toMatchObject([{ other: ORIGIN }])
    expect(h.granted.has(`${ORIGIN}/*`)).toBe(false)
  })
})

describe('deleted', () => {
  test('what was read of the open call: gone, and read again only from then on', async () => {
    await inCall(secret)
    await turn('erase')
    await say('Said after.')
    await h.leave(tab)
    expect(h.sent()).toEqual(['Sam Sample: Said after.'])
    expect(JSON.stringify(h.server.hits)).not.toContain(secret)
  })

  test('a caption still growing when it was deleted does not come back', async () => {
    tab.page.join('Weekly', { captions: true })
    const caption = tab.page.say('Alex Example', 'Said while')
    await h.wait(2_000)
    await turn('erase')
    caption.becomes('Said while it was off.')
    await h.wait(3_000)
    expect(await call()).toMatchObject({ turns: 0 })
  })

  test('a call not sent yet: gone here, and the server never sees it', async () => {
    h.server.fault = () => 'down'
    await inCall()
    // Not one request got out before it was deleted.
    h.granted.delete(`${ORIGIN}/*`)
    await h.leave(tab)
    const [track] = (await h.state()).tracks
    await h.ui({ type: 'ui/track', track: track?.id, action: 'delete' })
    expect((await h.state()).tracks).toEqual([])
    h.restartWorker()
    h.server.fault = null
    await h.connect()
    await h.tick()
    expect(h.server.tracks.size).toBe(0)
  })

  test.each(['part', 'complete'] as const)('while its %s is being sent: gone at the server too', async (step) => {
    await inCall()
    let deleting: Promise<unknown> | null = null
    h.server.fault = (hit) => {
      if (hit.step === step && !deleting) deleting = h.state().then(({ tracks }) => h.service.ui({ type: 'ui/track', track: tracks[0]?.id ?? '', action: 'delete' }))
      return null
    }
    await h.leave(tab)
    await deleting
    await h.tick()
    expect((await h.state()).tracks).toEqual([])
    expect(h.server.tracks.size).toBe(0)
  })

  test('at the very moment the server confirms the end: gone there too', async () => {
    await inCall()
    let id = ''
    h.server.fault = (hit) => {
      if (hit.step === 'part') void h.state().then(({ tracks }) => (id = tracks[0]?.id ?? ''))
      // Stored before the answer arrives: this request is held until the choice is on the disk.
      return null
    }
    const real = h.server.fetch([ORIGIN])
    h.server.fetch = () => async (url, init) => {
      const answer = await real(url, init)
      if (url.endsWith('/complete')) await h.service.ui({ type: 'ui/track', track: id, action: 'delete' })
      else await new Promise((resolve) => setTimeout(resolve, 20))
      return answer
    }
    await h.leave(tab)
    await h.tick()
    expect(id).not.toBe('')
    expect(h.server.tracks.size).toBe(0)
    expect((await h.state()).tracks).toEqual([])
  })

  test('when the server no longer has it: gone here', async () => {
    h.server.fault = (hit) => (hit.step === 'part' ? 'down' : null)
    await inCall()
    await h.leave(tab)
    h.server.fault = null
    h.server.tracks.clear()
    await h.ui({ type: 'ui/track', track: (await h.state()).tracks[0]?.id, action: 'delete' })
    await h.tick(3_600_000)
    expect((await h.state()).tracks).toEqual([])
    expect(h.server.steps().filter((step) => step === 'delete')).toHaveLength(1)
  })

  test('half sent and the server away: deleted there when it is back', async () => {
    h.server.fault = (hit) => (hit.step === 'part' ? 'down' : null)
    await inCall()
    await h.leave(tab)
    expect(h.server.tracks.size).toBe(1)
    h.server.fault = () => 'down'
    await h.ui({ type: 'ui/track', track: (await h.state()).tracks[0]?.id, action: 'delete' })
    expect((await h.state()).tracks).toMatchObject([{ deleting: true }])
    h.server.fault = null
    h.restartWorker()
    await h.tick(3_600_000)
    expect(h.server.tracks.size).toBe(0)
    expect((await h.state()).tracks).toEqual([])
  })
})
