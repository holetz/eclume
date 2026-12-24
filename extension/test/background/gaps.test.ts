import { beforeEach, describe, expect, test, vi } from 'vitest'
import { Database } from '../../src/core/db.ts'
import { Harness, ORIGIN, OTHER, TOKEN, type Tab } from '../harness.ts'

// Small gaps left by the audits of spec 806 (spec 811).

let h: Harness
let tab: Tab

async function inCall(title = 'Weekly') {
  h = await Harness.ready()
  tab = h.open()
  tab.page.join(title, { captions: true })
  await h.wait(5_000)
  tab.page.say('Alex Example', 'Said before.')
  await h.wait(3_000)
}

describe('an off press while a report is on its way', () => {
  test('the worker has it as soon as the answer arrives, so the popup and the icon say off', async () => {
    await inCall()
    let answer: () => void = () => undefined
    h.slow = new Promise((resolve) => (answer = resolve))
    tab.page.say('Alex Example', 'On its way.')
    h.now += 1_000
    tab.recorder.tick()
    await new Promise((resolve) => setTimeout(resolve, 40))
    void tab.recorder.turn(true)
    h.slow = null
    answer()
    // No time passes: nothing waits for the next sign of life.
    await h.settled()
    expect((await h.state(tab)).call).toMatchObject({ off: true, capturing: false })
    expect(h.icons.tabs.get(tab.id)).toBe('off')
  })
})

describe('the answer to the start of a call was lost', () => {
  async function lost() {
    h = await Harness.ready()
    tab = h.open()
    h.answersLost = true
    tab.page.join('Weekly', { captions: true })
    await h.wait(3_000)
    expect((await h.state(tab)).call).not.toBeNull()
  }
  const rows = () => new Database().run('readonly', async (tx) => [...(await tx.all('calls')), ...(await tx.all('tracks'))])

  test('the call is left before another answer: it ends there', async () => {
    await lost()
    h.answersLost = false
    tab.page.leave()
    await h.wait(7_000)
    expect((await h.state(tab)).call).toBeNull()
    expect(await new Database().run('readonly', (tx) => tx.all('calls'))).toEqual([])
    expect(tab.badge).toBeNull()
  })

  test('left while the worker still does not answer: it ends when it does', async () => {
    await lost()
    tab.page.leave()
    await h.wait(7_000)
    expect(tab.badge).toBeNull()
    h.answersLost = false
    await h.wait(3_000)
    expect((await h.state(tab)).call).toBeNull()
  })

  test('left while the start is on its way, and its answer is lost', async () => {
    h = await Harness.ready()
    tab = h.open()
    let answer: () => void = () => undefined
    h.slow = new Promise((resolve) => (answer = resolve))
    h.answersLost = true
    tab.page.join('Weekly', { captions: true })
    h.now += 1_000
    tab.recorder.tick()
    await new Promise((resolve) => setTimeout(resolve, 40))
    tab.page.leave()
    for (let i = 0; i < 7; i += 1) {
      h.now += 1_000
      tab.recorder.tick()
    }
    h.slow = null
    answer()
    await h.settled()
    h.answersLost = false
    await h.wait(3_000)
    expect((await h.state(tab)).call).toBeNull()
  })

  test('while the worker cannot be told, the next call has its sign, and off there is held to', async () => {
    await lost()
    h.answersLost = false
    h.workerFails = true
    tab.page.leave()
    await h.wait(7_000)
    expect(tab.badge).toBeNull()
    tab.page.join('Next', { captions: true })
    await h.wait(2_000)
    expect(tab.badge).toMatchObject({ state: 'problem' })
    void tab.recorder.turn(true)
    await h.settled()
    tab.page.say('Sam Sample', 'Said while it was off.')
    h.workerFails = false
    await h.wait(3_000)
    expect((await h.state(tab)).call).toMatchObject({ off: true, turns: 0 })
  })

  test('turned off before it was left: nothing of it is kept or said to be kept', async () => {
    await lost()
    void tab.recorder.turn(true)
    await h.settled()
    h.answersLost = false
    tab.page.leave()
    await h.wait(7_000)
    expect(await rows()).toEqual([])
    expect((await h.state(tab)).outcomes).toEqual([])
  })
})

describe('a call joined at once after one that was turned off', () => {
  // Not changed: with no screen between them the two look like one call whose controls were drawn again, and
  // reading it would go against the person's choice.
  test('stays off, the sign says so, and one press reads it from then on', async () => {
    await inCall()
    await tab.recorder.turn(true)
    tab.page.leave()
    tab.page.loseControls()
    tab.page.join('Next', { captions: true })
    tab.page.say('Sam Sample', 'Before the press.')
    await h.wait(8_000)
    expect(tab.badge).toMatchObject({ state: 'off', reason: 'call' })
    await tab.recorder.turn(false)
    await h.wait(1_000)
    tab.page.say('Sam Sample', 'After it.')
    await h.wait(3_000)
    await h.leave(tab)
    expect(h.sent()).toEqual(['Alex Example: Said before.', 'Sam Sample: After it.'])
  })
})

describe('a speaker with no name whose caption leaves quickly', () => {
  test('the sign still says names cannot be read, for a while', async () => {
    await inCall()
    const caption = tab.page.say('', 'Nobody knows who said this.')
    await h.wait(2_000)
    caption.remove()
    await h.wait(2_000)
    expect(tab.badge).toMatchObject({ state: 'problem', reading: 'no-names' })
    expect((await h.state(tab)).call).toMatchObject({ reading: 'no-names' })
    await h.wait(12_000)
    expect(tab.badge).toMatchObject({ state: 'on' })
  })

  test('a name that arrives after the text is no problem, even with the list drawn again', async () => {
    await inCall()
    const caption = tab.page.say('', 'Words first.')
    await h.wait(2_000)
    caption.remove()
    tab.page.say('Sam Sample', 'Words first. Then the name.')
    await h.wait(2_000)
    expect(tab.badge).toMatchObject({ state: 'on' })
  })
})

type Run = Database['run']
type Mode = Parameters<Run>[0]
/** The disk refuses what `refuse` picks, from now until the returned function is called. */
function breakDisk(refuse: (mode: Mode) => boolean): () => void {
  const real = Database.prototype.run
  const spy = vi.spyOn(Database.prototype, 'run').mockImplementation(function (this: Database, mode: Mode, work: Parameters<Run>[1]) {
    return refuse(mode) ? Promise.reject(new Error('disk')) : real.call(this, mode, work)
  } as Run)
  return () => spy.mockRestore()
}
/** Refuses every read once the connection was written: whatever comes after saving it fails. */
function afterSaving(): () => void {
  let saved = false
  return breakDisk((mode) => {
    if (mode === 'readwrite') saved = true
    return saved && mode === 'readonly'
  })
}
const granted = (origin: string) => h.granted.has(`${origin}/*`)

describe('the permission of an address, when the store fails while connecting', () => {
  beforeEach(() => {
    h = new Harness()
    h.origins = [ORIGIN, OTHER]
  })

  test('the first read fails: nothing was saved, and the new address keeps no permission', async () => {
    let failed = false
    const mend = breakDisk(() => !failed && (failed = true))
    await expect(h.connect()).rejects.toThrow('disk')
    mend()
    expect(granted(ORIGIN)).toBe(false)
  })

  test('the first read fails while connecting again to the server in use: its permission stays', async () => {
    await h.connect()
    let failed = false
    const mend = breakDisk(() => !failed && (failed = true))
    await expect(h.connect()).rejects.toThrow('disk')
    mend()
    expect(granted(ORIGIN)).toBe(true)
  })

  test.each([['the first connection', false], ['another server', true]])('saved, and what comes after fails: %s keeps its permission', async (_, before) => {
    if (before) await h.connect()
    const mend = afterSaving()
    await expect(h.connect(TOKEN, OTHER)).rejects.toThrow('disk')
    mend()
    expect((await h.state()).connection?.origin).toBe(OTHER)
    expect(granted(OTHER)).toBe(true)
  })
})

describe('what was saved is not said to have failed', () => {
  /** The write goes through, and the refresh after it fails. */
  const press = async (message: unknown) => {
    const mend = afterSaving()
    vi.spyOn(console, 'error').mockImplementation(() => undefined)
    const reply = await h.ui(message)
    mend()
    return reply
  }

  test('a call deleted from the list', async () => {
    await inCall()
    h.server.fault = () => 'down'
    await h.leave(tab)
    const [track] = (await h.state()).tracks
    expect(await press({ type: 'ui/track', track: track?.id, action: 'delete' })).toEqual({ ok: true })
    expect((await h.state()).tracks).not.toContainEqual(expect.objectContaining({ id: track?.id, deleting: false }))
  })

  test('what was read of the open call', async () => {
    await inCall()
    const call = (await h.state(tab)).call
    expect(await press({ type: 'ui/call', call: call?.id, action: 'erase' })).toEqual({ ok: true })
    expect((await h.state(tab)).call).toMatchObject({ turns: 0 })
  })
})
