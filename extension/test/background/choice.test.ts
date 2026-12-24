import { beforeEach, describe, expect, test } from 'vitest'
import { Database } from '../../src/core/db.ts'
import { Harness, type Tab } from '../harness.ts'

// "Turn off for this call" pressed on the page in every state in which the button is there and the worker
// does not have the call: it could not store the start, it is storing it, it is storing the end of the call
// before, or it lost the call. Spec 806 §What a person did wins.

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
/** A real press waits for no answer. */
const press = async (off: boolean) => {
  void tab.recorder.turn(off)
  await h.settled()
}
const call = async () => (await h.state(tab)).call
const stored = async () => JSON.stringify(await new Database().run('readonly', async (tx) => [await tx.all('calls'), await tx.all('turns'), await tx.all('parts'), await tx.all('tracks')]))
const act = async (action: 'on' | 'off' | 'erase') => h.ui({ type: 'ui/call', call: (await call())?.id ?? '', action })
/** Nothing in the extension does it: the browser cleared part of its data. */
const lose = () => new Database().run('readwrite', async (tx) => {
  for (const open of await tx.all('calls')) tx.delete('calls', open.id)
})
/** Holds the worker's answers from now on. */
function hold(): () => void {
  let answer: () => void = () => undefined
  h.slow = new Promise((resolve) => (answer = resolve))
  return () => {
    h.slow = null
    answer()
  }
}
const look = async (ms = 1_000) => {
  h.now += ms
  tab.recorder.tick()
  // The answer is held, so nothing here waits for it.
  await new Promise((resolve) => setTimeout(resolve, 40))
}

/** The call is off, was never read, and the next one is. */
async function offUntilItEnds() {
  await say(secret)
  await h.wait(12_000)
  expect(tab.badge).toMatchObject({ state: 'off', reason: 'call' })
  expect(await call()).toMatchObject({ off: true, capturing: false, turns: 0, title: null })
  expect(await stored()).not.toContain(secret)
  await h.leave(tab)
  expect(h.server.tracks.size).toBe(0)
  await inCall('In the next call.', 'Next')
  await h.leave(tab)
  expect(h.sent()).toEqual(['Alex Example: In the next call.'])
  expect(h.server.closed.map((track) => track.title)).toEqual(['Next'])
  expect(JSON.stringify(h.server.hits)).not.toContain(secret)
}

describe('the start of the call could not be stored', () => {
  async function notStarted() {
    h.workerFails = true
    tab.page.join('Private', { captions: true })
    await h.wait(3_000)
    expect(tab.badge).toMatchObject({ state: 'problem' })
  }

  test('turned off: the sign says off at once, through every retry, and nothing of the call is read or sent', async () => {
    await notStarted()
    await press(true)
    expect(tab.badge).toMatchObject({ state: 'off', reason: 'call' })
    await say(secret)
    await h.wait(10_000)
    expect(tab.badge).toMatchObject({ state: 'off', reason: 'call' })
    h.workerFails = false
    await h.wait(2_000)
    await offUntilItEnds()
  })

  test('turned off, and the worker restarted before and after it stores the choice', async () => {
    await notStarted()
    await press(true)
    h.restartWorker()
    await say(secret)
    h.workerFails = false
    await h.wait(2_000)
    h.restartWorker()
    await h.tick(1_000)
    await offUntilItEnds()
  })

  test('the choice goes with the start: the worker never has the call as one to read', async () => {
    await notStarted()
    await press(true)
    const replies: unknown[] = []
    const page = h.service.page.bind(h.service)
    h.service.page = async (message, sender) => {
      const reply = await page(message, sender)
      replies.push('state' in reply && reply.state)
      return reply
    }
    h.workerFails = false
    await h.wait(3_000)
    expect(replies.length).toBeGreaterThan(0)
    expect(replies).not.toContain('on')
  })

  test('turned off: captions are not turned on, though it is allowed for the site', async () => {
    await h.allowSite({ captions: true })
    h.workerFails = true
    tab.page.join('Private')
    await h.wait(3_000)
    await press(true)
    h.workerFails = false
    await h.wait(5_000)
    await new Promise((resolve) => setTimeout(resolve, 300))
    expect(tab.page.captionsOn()).toBe(false)
    expect(tab.badge?.state).toBe('off')
  })

  test('off and then on: the last press wins, and what was said in between is not read', async () => {
    await notStarted()
    await press(true)
    await say(secret)
    await press(false)
    // It can still be turned off: the sign offers that, and not to turn on what already is.
    expect(tab.badge).toMatchObject({ state: 'problem', reading: 'reading' })
    h.workerFails = false
    await h.wait(3_000)
    expect(tab.badge?.state).toBe('on')
    await say('Said after.')
    expect(await stored()).not.toContain(secret)
    await h.leave(tab)
    expect(h.sent()).toEqual(['Sam Sample: Said after.'])
  })

  test('off, on and off again: off', async () => {
    await notStarted()
    for (const off of [true, false, true]) await press(off)
    expect(tab.badge?.state).toBe('off')
    h.workerFails = false
    await h.wait(3_000)
    await offUntilItEnds()
  })

  test('left before it was stored: the next call is read, and no sign of the first one stays on the page', async () => {
    await notStarted()
    await press(true)
    tab.page.leave()
    await h.wait(1_000)
    expect(tab.badge).toBeNull()
    h.workerFails = false
    await inCall('In the next call.', 'Next')
    expect(tab.badge?.state).toBe('on')
    await h.leave(tab)
    expect(h.sent()).toEqual(['Alex Example: In the next call.'])
  })

  test('the site turned off and on meanwhile: still off for this call', async () => {
    await notStarted()
    await press(true)
    await h.ui({ type: 'ui/site', site: h.site.id, enabled: false })
    h.workerFails = false
    await h.wait(12_000)
    expect(await call()).toBeNull()
    await h.ui({ type: 'ui/site', site: h.site.id, enabled: true })
    await h.wait(12_000)
    await offUntilItEnds()
  })
})

describe('the worker is storing the start', () => {
  /** The first try failed, so the button is on the page while the second one is on its way. */
  async function starting() {
    h.workerFails = true
    tab.page.join('Private', { captions: true })
    await h.wait(2_000)
    h.workerFails = false
    const answer = hold()
    await look()
    return answer
  }

  test('its answer was lost, and the call is turned off before the next try: off', async () => {
    const page = h.service.page.bind(h.service)
    let lost = true
    h.service.page = async (message, sender) => {
      const reply = await page(message, sender)
      if (lost) throw new Error('the answer was lost')
      return reply
    }
    tab.page.join('Private', { captions: true })
    await h.wait(3_000)
    expect(await call()).toMatchObject({ off: false })
    await press(true)
    lost = false
    await h.wait(2_000)
    await offUntilItEnds()
  })

  test('turned off: captions are not turned on by an answer that says to', async () => {
    await h.allowSite({ captions: true })
    h.workerFails = true
    tab.page.join('Private')
    await h.wait(2_000)
    h.workerFails = false
    const answer = hold()
    await look()
    void tab.recorder.turn(true)
    answer()
    await h.settled()
    await new Promise((resolve) => setTimeout(resolve, 300))
    expect(tab.page.captionsOn()).toBe(false)
    expect(tab.badge?.state).toBe('off')
  })

  test('turned off: off when the answer comes, whatever it says, and what is said never leaves the page', async () => {
    const messages: unknown[] = []
    const page = h.service.page.bind(h.service)
    h.service.page = (message, sender) => {
      messages.push(message)
      return page(message, sender)
    }
    const answer = await starting()
    void tab.recorder.turn(true)
    expect(tab.badge).toMatchObject({ state: 'off', reason: 'call' })
    tab.page.say('Sam Sample', secret)
    await look()
    answer()
    await h.wait(2_000)
    await offUntilItEnds()
    expect(messages.length).toBeGreaterThan(3)
    expect(JSON.stringify(messages)).not.toContain(secret)
  })

  test('turned off and left before the answer: nothing is sent, and the next call is read', async () => {
    const answer = await starting()
    void tab.recorder.turn(true)
    tab.page.leave()
    await look()
    tab.page.join('Next', { captions: true })
    await look()
    answer()
    await h.settled()
    await inCall('In the next call.', 'Next')
    expect(tab.badge?.state).toBe('on')
    await h.leave(tab)
    expect(h.sent()).toEqual(['Alex Example: In the next call.'])
    expect((await h.state()).outcomes.filter((o) => o.result === 'nothing-read')).toEqual([])
  })

  test('the answer about a call already left does not undo the choice for the next one', async () => {
    const answer = await starting()
    tab.page.leave()
    await look()
    tab.page.join('Next', { captions: true })
    await look()
    void tab.recorder.turn(true)
    answer()
    await h.settled()
    await say(secret)
    expect(tab.badge?.state).toBe('off')
    expect(await call()).toMatchObject({ off: true, turns: 0 })
    await h.leave(tab)
    expect(h.server.tracks.size).toBe(0)
  })
})

describe('the end of the call before could not be stored', () => {
  test('the next one turned off meanwhile is off, and the first one is sent', async () => {
    await inCall()
    h.workerFails = true
    tab.page.leave()
    await h.wait(2_000)
    tab.page.join('Private', { captions: true })
    await h.wait(2_000)
    expect(tab.badge?.state).toBe('problem')
    await press(true)
    expect(tab.badge).toMatchObject({ state: 'off', reason: 'call' })
    await say(secret)
    expect(tab.badge?.state).toBe('off')
    // The end is stored first. The sign does not go away while the start is not.
    const answer = hold()
    h.workerFails = false
    await look()
    answer()
    h.workerFails = true
    await h.settled()
    expect(tab.badge?.state).toBe('off')
    h.workerFails = false
    await h.wait(3_000)
    await say(secret)
    expect(await call()).toMatchObject({ off: true, turns: 0 })
    await h.leave(tab)
    expect(h.sent()).toEqual(['Alex Example: Said before.'])
    expect(JSON.stringify(h.server.hits)).not.toContain(secret)
  })

  test('on the page of no call there is nothing to turn off, and a press changes nothing for the next', async () => {
    await inCall()
    h.workerFails = true
    tab.page.leave()
    await h.wait(2_000)
    expect(tab.badge).toMatchObject({ state: 'problem', over: true })
    await press(true)
    h.workerFails = false
    await h.wait(2_000)
    await inCall('In the next call.', 'Next')
    await h.leave(tab)
    expect(h.sent()).toEqual(['Alex Example: Said before.', 'Alex Example: In the next call.'])
  })
})

describe('the worker lost the call', () => {
  test.each(['the page', 'the popup'])('turned off on %s before: the call that takes its place is off', async (where) => {
    await inCall()
    if (where === 'the page') await press(true)
    else await act('off')
    await h.wait(2_000)
    await lose()
    await h.wait(12_000)
    await say(secret)
    expect(tab.badge).toMatchObject({ state: 'off', reason: 'call' })
    expect(await call()).toMatchObject({ off: true, turns: 0 })
    expect(await stored()).not.toContain(secret)
  })

  /** Not one word of `gap` reaches the worker, the disk or the server; everything else does, once. */
  async function goesOn(before: string[], messages: unknown[]) {
    await h.wait(3_000)
    expect(tab.badge?.state).toBe('on')
    await say('Said after.')
    await h.wait(12_000)
    tab.page.redraw()
    await h.wait(2_000)
    expect(await call()).toMatchObject({ off: false, capturing: true })
    expect(await stored()).not.toContain(secret)
    expect(JSON.stringify(messages)).not.toContain(secret)
    await h.leave(tab)
    expect(h.sent()).toEqual([...before, 'Sam Sample: Said after.'])
    expect(JSON.stringify(h.server.hits)).not.toContain(secret)
  }
  const listen = () => {
    const messages: unknown[] = []
    const page = h.service.page.bind(h.service)
    h.service.page = (message, sender) => {
      messages.push(message)
      return page(message, sender)
    }
    return messages
  }

  test.each([[true, 'another caption'], [true, 'the same caption'], [false, 'another caption'], [false, 'the same caption']])('turned off and on, neither stored, with something read and not stored: %s, and the words in between in %s', async (pending, where) => {
    tab.page.join('Weekly', { captions: true })
    await h.wait(5_000)
    const messages = listen()
    if (pending) h.workerFails = true
    const caption = tab.page.say('Alex Example', 'Said before.')
    await h.wait(2_000)
    h.workerFails = true
    await press(true)
    if (where === 'the same caption') caption.becomes(`Said before. ${secret}`)
    else await say(secret)
    await h.wait(1_000)
    await press(false)
    await lose()
    h.workerFails = false
    // What the worker had already stored went with the row: nothing deletes it but the browser.
    await goesOn(pending ? ['Alex Example: Said before.'] : [], messages)
  })

  /** Read again long before the call is lost, with a caption still not stored at that moment. */
  test.each<[string, () => Promise<unknown>, () => Promise<unknown>]>([
    ['turned off and on on the page', () => press(true), () => press(false)],
    ['turned off and on in the popup', () => act('off'), () => act('on')],
    ['the site turned off and on', () => h.ui({ type: 'ui/site', site: h.site.id, enabled: false }), () => h.ui({ type: 'ui/site', site: h.site.id, enabled: true })],
    ['turned off and on, and the page script replaced', () => act('off'), async () => {
      await act('on')
      tab.replaceScript()
    }],
  ])('%s, both stored: what was said in between stays out of the call that takes its place', async (_, off, on) => {
    await inCall()
    const messages = listen()
    await off()
    await say(secret)
    await on()
    await h.wait(2_000)
    h.workerFails = true
    const first = tab.page.say('Alex Example', 'Not stored yet.')
    await h.wait(1_000)
    tab.page.say('Sam Sample', 'Nor this.')
    await h.wait(1_000)
    // The site drops a caption from the page, so what is left does not say by itself where reading began.
    first.remove()
    await lose()
    h.workerFails = false
    await goesOn(['Alex Example: Not stored yet.', 'Sam Sample: Nor this.'], messages)
  })

  test('what was read was deleted before: it does not come back in the call that takes its place', async () => {
    await inCall(secret)
    await act('erase')
    await h.wait(2_000)
    const messages = listen()
    h.workerFails = true
    const first = tab.page.say('Alex Example', 'Not stored yet.')
    await h.wait(1_000)
    tab.page.say('Sam Sample', 'Nor this.')
    await h.wait(1_000)
    first.remove()
    await lose()
    h.workerFails = false
    await goesOn(['Alex Example: Not stored yet.', 'Sam Sample: Nor this.'], messages)
  })

  test('turned off in the popup, the page script replaced, and then lost: off', async () => {
    await inCall()
    await act('off')
    tab.replaceScript()
    await h.wait(2_000)
    await lose()
    await h.wait(12_000)
    await say(secret)
    expect(await call()).toMatchObject({ off: true, turns: 0 })
  })

  test('turned off, on again and lost: read', async () => {
    await inCall()
    await press(true)
    await lose()
    await press(false)
    await h.wait(12_000)
    await say('Said after.')
    expect(await call()).toMatchObject({ off: false, turns: 1 })
  })

  test('and could not store it again: turned off then, it is off, and what was read before is kept', async () => {
    await inCall()
    h.workerFails = true
    await say('Just before.')
    await lose()
    // The worker says it has no such call, and then fails.
    const page = h.service.page.bind(h.service)
    let fails = true
    h.service.page = async (message, sender) => {
      if (fails && message.type !== 'call/report') throw new Error('not stored')
      return page(message, sender)
    }
    h.workerFails = false
    await h.wait(3_000)
    expect(tab.badge?.state).toBe('problem')
    await press(true)
    expect(tab.badge?.state).toBe('off')
    await say(secret)
    fails = false
    await h.wait(3_000)
    await say(secret)
    expect(await call()).toMatchObject({ off: true, turns: 1 })
    await h.leave(tab)
    expect(h.sent()).toContain('Sam Sample: Just before.')
    expect(JSON.stringify(h.server.hits)).not.toContain(secret)
  })
})

describe('a choice stored late', () => {
  test('the track ends when it was pressed, also when the call ended before it was stored', async () => {
    await inCall()
    h.workerFails = true
    const at = h.now
    await press(true)
    await h.wait(60_000)
    tab.page.leave()
    await h.wait(7_000)
    h.workerFails = false
    await h.wait(3_000)
    await h.service.idle()
    await h.settled()
    expect(h.sent()).toEqual(['Alex Example: Said before.'])
    expect(h.server.closed.map((track) => Date.parse(track.ended_at ?? ''))).toEqual([at])
  })

  test('pressed while the page was already leaving: the track ends when the call did', async () => {
    await inCall()
    tab.page.loseControls()
    await h.wait(1_000)
    const at = h.now
    await h.wait(2_000)
    await press(true)
    await h.wait(5_000)
    await h.service.idle()
    await h.settled()
    expect(h.server.closed.map((track) => Date.parse(track.ended_at ?? ''))).toEqual([at])
  })

  test('the clock was set back after an earlier press: the new one still counts', async () => {
    await inCall()
    await act('off')
    await act('on')
    await h.wait(2_000)
    h.now -= 3_600_000
    await press(true)
    await h.wait(2_000)
    await say(secret)
    expect(await call()).toMatchObject({ off: true })
    expect(await stored()).not.toContain(secret)
  })

  test('nothing was said before it: nothing is sent when the call ends first', async () => {
    tab.page.join('Private', { captions: true })
    await h.wait(5_000)
    h.workerFails = true
    await press(true)
    await say(secret)
    tab.page.leave()
    await h.wait(7_000)
    h.workerFails = false
    await h.wait(3_000)
    await h.service.idle()
    await h.settled()
    expect(h.server.tracks.size).toBe(0)
  })

  test.each(['in the same caption', 'in another one'])('off and on before either was stored: what was said in between, %s, is never read, and nothing is twice', async (where) => {
    tab.page.join('Weekly', { captions: true })
    await h.wait(5_000)
    const growing = tab.page.say('Alex Example', 'Said before.')
    await h.wait(3_000)
    h.workerFails = true
    await press(true)
    if (where === 'in the same caption') growing.becomes(`Said before. ${secret}`)
    else await say(secret)
    await h.wait(1_000)
    await press(false)
    h.workerFails = false
    await h.wait(3_000)
    await say('Said after.')
    await h.leave(tab)
    expect(h.sent()).toEqual(['Alex Example: Said before.', 'Sam Sample: Said after.'])
  })

  test('a press on the page that arrives after a later one in the popup does not undo it', async () => {
    await inCall()
    await act('off')
    await h.wait(1_000)
    const page = h.service.page.bind(h.service)
    let lost = true
    h.service.page = async (message, sender) => {
      const reply = await page(message, sender)
      // Stored, and its answer lost.
      if (lost && message.type === 'call/off') throw new Error('the answer was lost')
      return reply
    }
    await press(false)
    await h.wait(1_000)
    await act('off')
    lost = false
    await h.wait(3_000)
    await say(secret)
    expect(await call()).toMatchObject({ off: true, turns: 1 })
    expect(tab.badge?.state).toBe('off')
  })
})

test.each([15_000, 1_000])('turned off while a report is on its way and left %i ms later: nothing said after the press is read or sent', async (later) => {
  await inCall()
  const answer = hold()
  tab.page.say('Sam Sample', 'Just before.')
  await look()
  void tab.recorder.turn(true)
  const at = h.now
  tab.page.say('Sam Sample', secret)
  await look()
  answer()
  await h.wait(later)
  expect(tab.badge?.state).toBe('off')
  expect(await stored()).not.toContain(secret)
  await h.leave(tab)
  expect(h.sent()).toEqual(['Alex Example: Said before.', 'Sam Sample: Just before.'])
  expect(h.server.closed.map((track) => Date.parse(track.ended_at ?? ''))).toEqual([at])
  expect(JSON.stringify(h.server.hits)).not.toContain(secret)
})
