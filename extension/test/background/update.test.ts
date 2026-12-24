import { expect, test } from 'vitest'
import { Harness } from '../harness.ts'

test('a new version waits for the call, on or off, and not for what is still to be sent', async () => {
  const h = await Harness.ready()
  expect(await h.service.free()).toBe(true)
  const tab = h.open()
  expect(await h.service.free()).toBe(true)

  tab.page.join('Weekly', { captions: true })
  await h.wait()
  tab.page.say('Alex Example', 'Good morning.')
  await h.wait()
  expect(await h.service.free()).toBe(false)
  const call = (await h.state(tab)).call
  await h.ui({ type: 'ui/call', call: call?.id, action: 'off' })
  expect(await h.service.free()).toBe(false)
  await h.ui({ type: 'ui/call', call: call?.id, action: 'on' })

  h.server.fault = () => 'down'
  await h.leave(tab)
  expect((await h.state()).tracks).toHaveLength(1)
  expect(await h.service.free()).toBe(true)
})

test('a call left by a browser that closed holds nothing back', async () => {
  const h = await Harness.ready()
  const tab = h.open()
  tab.page.join('Weekly', { captions: true })
  await h.wait()
  h.openTabs.delete(tab.id)
  h.restartWorker()
  expect(await h.service.free()).toBe(true)
})

test('a page of the extension that is open is not closed under the person', async () => {
  const h = await Harness.ready()
  h.visible = true
  expect(await h.service.free()).toBe(false)
  h.visible = false
  expect(await h.service.free()).toBe(true)
})
