import { beforeEach, describe, expect, test } from 'vitest'
import type { Site } from '../../src/sites/adapter.ts'
import { Harness, START, type Tab } from '../harness.ts'

/**
 * What every site must do, over its synthetic page and the real recorder, worker and sender. A new
 * adapter passes this suite before it is registered.
 */
export function siteBehaviour(site: Site): void {
  describe(`${site.id}: a call becomes a track`, () => {
    let h: Harness
    let tab: Tab
    beforeEach(async () => {
      h = await Harness.ready({ site })
      tab = h.open()
    })

    test('nothing is read on the join screen', async () => {
      await h.wait(3_000)
      expect(tab.badge).toBeNull()
      expect((await h.state(tab)).call).toBeNull()
    })

    test('start, title, turns with their times, and end', async () => {
      tab.page.join('Project weekly', { captions: true })
      await h.wait(2_000)
      const caption = tab.page.say('Alex Example', 'Let us')
      await h.wait(1_000)
      caption.becomes('Let us start with the schedule.')
      await h.wait(3_000)
      tab.page.say('Sam Sample', 'The first item is done.')
      await h.wait(4_000)
      expect(tab.badge?.state).toBe('on')
      await h.leave(tab)
      expect(h.server.closed).toHaveLength(1)
      const [track] = h.server.closed
      expect(track).toMatchObject({ platform: site.platform, title: 'Project weekly', started_at: new Date(START + 1_000).toISOString(), ended_at: new Date(START + 11_000).toISOString() })
      expect(track?.parts.get(1)).toEqual([
        { name: 'Alex Example', start_ms: 1_640, end_ms: 3_000, text: 'Let us start with the schedule.' },
        { name: 'Sam Sample', start_ms: 4_620, end_ms: 6_000, text: 'The first item is done.' },
      ])
      expect(tab.badge).toBeNull()
    })

    test('what the organization writes after a name is not sent, and a new page script goes on in the same turn', async () => {
      tab.page.join('Weekly', { captions: true })
      await h.wait()
      const caption = tab.page.say('Alex Example - Branch 12', 'Let us')
      await h.wait(2_000)
      tab.replaceScript()
      caption.becomes('Let us start.')
      await h.wait(2_000)
      await h.leave(tab)
      expect(h.sent()).toEqual(['Alex Example: Let us start.'])
    })

    test('a caption corrected while it grows is one turn', async () => {
      tab.page.join('Weekly', { captions: true })
      const caption = tab.page.say('Alex Example', 'I')
      for (const text of ['I think we shoud', 'I think we should go', 'I think, we should go to the next item.', 'I think we should go to the next item!']) {
        await h.wait()
        caption.becomes(text)
      }
      await h.wait()
      await h.leave(tab)
      expect(h.sent()).toEqual(['Alex Example: I think we should go to the next item!'])
    })

    test('two people alternating, and the same words said twice, are all turns', async () => {
      tab.page.join('Weekly', { captions: true })
      const lines: [string, string][] = [['Alex Example', 'Yes.'], ['Sam Sample', 'Yes.'], ['Alex Example', 'Yes.'], ['Alex Example', 'Yes.'], ['Sam Sample', 'Good.']]
      for (const [name, text] of lines) {
        tab.page.say(name, text)
        await h.wait()
      }
      await h.leave(tab)
      expect(h.sent()).toEqual(lines.map(([name, text]) => `${name}: ${text}`))
    })

    test('a list drawn again repeats nothing and loses nothing', async () => {
      tab.page.join('Weekly', { captions: true })
      tab.page.say('Alex Example', 'First sentence here.')
      await h.wait()
      const growing = tab.page.say('Sam Sample', 'Second sentence')
      await h.wait()
      tab.page.redraw()
      await h.wait()
      growing.becomes('Second sentence grows.')
      tab.page.say('Alex Example', 'Third sentence.')
      tab.page.redraw()
      await h.wait()
      await h.leave(tab)
      expect(h.sent()).toEqual(['Alex Example: First sentence here.', 'Sam Sample: Second sentence grows.', 'Alex Example: Third sentence.'])
    })

    test('captions that leave the page stay in the track', async () => {
      tab.page.join('Weekly', { captions: true })
      const first = tab.page.say('Alex Example', 'First sentence here.')
      await h.wait()
      tab.page.say('Sam Sample', 'Second sentence.')
      first.remove()
      await h.wait()
      await h.leave(tab)
      expect(h.sent()).toHaveLength(2)
    })

    test('the last title of the call is the one sent', async () => {
      tab.page.join('Weekly', { captions: true })
      tab.page.say('Alex Example', 'Hello.')
      await h.wait(5_000)
      tab.page.rename('Weekly, second half')
      await h.wait(5_000)
      await h.leave(tab)
      expect(h.server.closed.map((t) => t.title)).toEqual(['Weekly, second half'])
    })

    test('the title the site shows while the call is ending is not the one sent', async () => {
      tab.page.join('Weekly', { captions: true })
      tab.page.say('Alex Example', 'Hello.')
      await h.wait(5_000)
      tab.page.rename('Calendar')
      await h.wait(2_000)
      await h.leave(tab)
      expect(h.server.closed.map((t) => t.title)).toEqual(['Weekly'])
    })

    test('controls that vanish for a moment do not end the call', async () => {
      tab.page.join('Weekly', { captions: true })
      tab.page.say('Alex Example', 'Hello.')
      await h.wait(5_000)
      tab.page.loseControls()
      await h.wait(2_000)
      tab.page.findControls()
      await h.wait(2_000)
      tab.page.say('Sam Sample', 'Hello to you.')
      await h.wait(2_000)
      await h.leave(tab)
      expect(h.server.closed).toHaveLength(1)
      expect(h.sent()).toHaveLength(2)
    })

    test('another part of the site never becomes the title', async () => {
      tab.page.join('Weekly', { captions: true })
      tab.page.say('Alex Example', 'Hello.')
      await h.wait(5_000)
      tab.page.lookElsewhere('Sam Sample')
      await h.wait(10_000)
      expect((await h.state(tab)).call?.title).toBe('Weekly')
      tab.page.lookBack()
      await h.wait(5_000)
      await h.leave(tab)
      expect(h.server.closed.map((t) => t.title)).toEqual(['Weekly'])
    })

    test('leaving and joining another call without a reload gives two tracks', async () => {
      tab.page.join('First call', { captions: true })
      tab.page.say('Alex Example', 'In the first.')
      await h.wait(5_000)
      tab.page.leave()
      await h.wait(1_000)
      tab.page.join('Second call', { captions: true })
      tab.page.say('Sam Sample', 'In the second.')
      await h.wait(5_000)
      await h.leave(tab)
      expect(h.server.closed.map((t) => t.title)).toEqual(['First call', 'Second call'])
      expect(h.sent()).toEqual(['Alex Example: In the first.', 'Sam Sample: In the second.'])
      const [first, second] = h.server.closed
      expect(Date.parse(first?.ended_at ?? '')).toBeLessThanOrEqual(Date.parse(second?.started_at ?? ''))
    })

    test('captions absent: said on the page and on the icon, and the title and limits still go', async () => {
      tab.page.join('Quiet call')
      await h.wait(5_000)
      expect(tab.badge).toMatchObject({ state: 'problem', reading: 'captions-off' })
      expect(h.icons.tabs.get(tab.id)).toBe('problem')
      await h.leave(tab)
      expect(h.server.closed).toMatchObject([{ title: 'Quiet call', state: 'closed' }])
      expect((await h.state()).outcomes).toMatchObject([{ title: 'Quiet call', result: 'sent-without-captions' }])
    })

    test('captions with no names: said, not sent as nobody', async () => {
      tab.page.join('Weekly', { captions: true })
      tab.page.say('', 'Who said this?')
      await h.wait(12_000)
      expect(tab.badge).toMatchObject({ state: 'problem', reading: 'no-names' })
      await h.leave(tab)
      expect(h.sent()).toEqual([])
    })

    test('one person without a name, among others with one, is said too', async () => {
      tab.page.join('Weekly', { captions: true })
      tab.page.say('Alex Example', 'I have a name.')
      tab.page.say('', 'Who said this?')
      await h.wait(12_000)
      expect(tab.badge).toMatchObject({ state: 'problem', reading: 'no-names' })
      await h.leave(tab)
      expect(h.sent()).toEqual(['Alex Example: I have a name.'])
    })

    test('captions are turned on when allowed, once, and never after the person turned them off', async () => {
      await h.allowSite({ captions: true })
      tab.page.join('Weekly')
      await h.wait(1_000)
      await expect.poll(() => tab.page.captionsOn(), { timeout: 5_000 }).toBe(true)
      await h.wait(2_000)
      tab.page.setCaptions(false)
      await h.wait(30_000)
      h.restartWorker()
      tab.replaceScript()
      await h.wait(15_000)
      expect(tab.page.captionsOn()).toBe(false)
      expect(tab.badge?.reading).toBe('captions-off')
    })

    test('captions the person already had on are left as they are', async () => {
      await h.allowSite({ captions: true })
      tab.page.join('Weekly', { captions: true })
      await h.wait(2_000)
      tab.page.setCaptions(false)
      await h.wait(15_000)
      await new Promise((resolve) => setTimeout(resolve, 300))
      expect(tab.page.captionsOn()).toBe(false)
    })

    test('captions the person turned off stay off when turning them on is allowed later', async () => {
      tab.page.join('Weekly', { captions: true })
      await h.wait(2_000)
      tab.page.setCaptions(false)
      await h.wait(2_000)
      await h.allowSite({ captions: true })
      await h.wait(12_000)
      await new Promise((resolve) => setTimeout(resolve, 300))
      expect(tab.page.captionsOn()).toBe(false)
    })

    test('captions are not touched without permission, and the person can ask for them', async () => {
      tab.page.join('Weekly')
      await h.wait(12_000)
      expect(tab.page.captionsOn()).toBe(false)
      await tab.recorder.turnCaptionsOn()
      expect(tab.page.captionsOn()).toBe(true)
    })
  })
}
