import { beforeEach, describe, expect, test } from 'vitest'
import { Harness, type Tab } from '../harness.ts'

// What the desktop app is told about the calls. It stops its recording at `ended`, so nothing but the end of a
// call may be one.
describe('the desktop app is told of the calls', () => {
  let h: Harness
  let tab: Tab
  beforeEach(async () => {
    h = await Harness.ready()
    h.told = []
    tab = h.open()
    tab.page.join('Weekly', { captions: true })
    await h.wait(5_000)
  })

  test('a call left for certain ends at once, and the next one is another', async () => {
    expect(h.told).toEqual(['started A'])
    tab.page.leave()
    await h.wait()
    expect(h.told).toEqual(['started A', 'ended A'])
    tab.page.join('Planning')
    await h.wait()
    expect(h.told).toEqual(['started A', 'ended A', 'started B'])
  })

  test('controls that go away after the person pressed the one that leaves are the end', async () => {
    tab.recorder.press(tab.page.leaveControl())
    tab.page.loseControls()
    await h.wait()
    expect(h.told).toEqual(['started A', 'ended A'])
  })

  test('a press somewhere else, or long before, is not', async () => {
    tab.recorder.press(tab.doc.body)
    tab.page.loseControls()
    await h.wait(3_000)
    tab.page.findControls()
    await h.wait()
    tab.recorder.press(tab.page.leaveControl())
    await h.wait(16_000)
    tab.page.loseControls()
    await h.wait(3_000)
    expect(h.told).toEqual(['started A'])
  })

  test('controls that go away by themselves are not an end: the same call that comes back is the same', async () => {
    tab.page.loseControls()
    await h.wait(6_000)
    expect(h.told).toEqual(['started A', 'gone A'])
    tab.page.findControls()
    await h.wait(5_000)
    expect(h.told).toEqual(['started A', 'gone A', 'back A'])
    tab.page.leave()
    await h.wait()
    expect(h.told).toEqual(['started A', 'gone A', 'back A', 'ended A'])
  })

  test('another call after controls that went away is another one', async () => {
    tab.page.loseControls()
    await h.wait(6_000)
    tab.page.join('Planning')
    await h.wait(5_000)
    expect(h.told).toEqual(['started A', 'gone A', 'started B'])
  })

  test('a call with no title after controls that went away is another one, a moment later', async () => {
    tab.page.loseControls()
    await h.wait(6_000)
    tab.page.join('')
    await h.wait(5_000)
    expect(h.told).toEqual(['started A', 'gone A'])
    await h.wait(20_000)
    expect(h.told).toEqual(['started A', 'gone A', 'started B'])
  })

  test('a tab closed, crashed, or closed after its controls went away is the end', async () => {
    await h.closeTab(tab)
    expect(h.told).toEqual(['started A', 'ended A'])
    const second = h.open(2)
    second.page.join('Second')
    await h.wait(2_000)
    await h.closeTab(second, { crashed: true })
    const third = h.open(3)
    third.page.join('Third')
    await h.wait(5_000)
    third.page.loseControls()
    await h.wait(6_000)
    await h.closeTab(third)
    expect(h.told).toEqual(['started A', 'ended A', 'started B', 'ended B', 'started C', 'gone C', 'ended C'])
  })

  test('a stopped worker tells nothing twice and misses no end', async () => {
    h.restartWorker()
    await h.wait(12_000)
    expect(h.told).toEqual(['started A'])
    h.restartWorker()
    tab.page.leave()
    await h.wait()
    expect(h.told).toEqual(['started A', 'ended A'])
  })

  test('a call turned off is still a call', async () => {
    const id = (await h.state(tab)).call?.id
    await h.ui({ type: 'ui/call', call: id, action: 'off' })
    await h.wait(2_000)
    expect(h.told).toEqual(['started A'])
    tab.page.leave()
    await h.wait()
    expect(h.told).toEqual(['started A', 'ended A'])
  })
})

test('nothing is told until the person allows it, and then the call going on is', async () => {
  const h = await Harness.ready()
  const tab = h.open()
  tab.page.join('Weekly')
  await h.wait(2_000)
  expect((await h.state()).app).toEqual({ allowed: false, found: null })
  h.told = []
  expect(await h.ui({ type: 'ui/app' })).toEqual({ ok: true })
  expect(h.told).toEqual(['started A'])
  expect((await h.state()).app).toEqual({ allowed: true, found: true })
})

test('allowed while a worker runs: nothing is taken as told until a worker that can tell it', async () => {
  const h = await Harness.ready()
  h.told = []
  h.appStarting = true
  const tab = h.open()
  tab.page.join('Weekly')
  await h.wait(2_000)
  await h.ui({ type: 'ui/app' })
  expect((await h.state()).app).toEqual({ allowed: true, found: null })
  expect(h.told).toEqual([])
  h.restartWorker()
  h.appStarting = false
  await h.wait(10_000)
  expect(h.told).toEqual(['started A'])
})

test('an app that does not answer is said, and the call is read and sent all the same', async () => {
  const h = await Harness.ready()
  h.told = []
  h.appThere = false
  expect(await h.ui({ type: 'ui/app' })).toEqual({ error: 'no-app' })
  const tab = h.open()
  tab.page.join('Weekly', { captions: true })
  tab.page.say('Alex Example', 'Hello.')
  await h.wait(5_000)
  await h.leave(tab)
  expect(h.sent()).toEqual(['Alex Example: Hello.'])
  expect((await h.state()).app).toEqual({ allowed: true, found: false })
})
