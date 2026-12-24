import { describe, expect, test } from 'vitest'
import type { Turn } from '../../src/core/model.ts'
import { clean, clip, continues, pieces } from '../../src/core/text.ts'
import { TurnTracker } from '../../src/core/turns.ts'

const entry = (name: string, text: string) => ({ node: {}, name, text })
const texts = (turns: Turn[]) => turns.map((t) => `${t.seq} ${t.name}: ${t.text}`)

describe('text', () => {
  test('clean leaves what the server can store', () => {
    expect(clean(' a\u0000b\n\tc\u0085 \ud800 ')).toBe('a b c \ufffd')
  })
  test('lengths count characters, as the server does', () => {
    expect(clip('😀😀😀', 2)).toBe('😀😀')
    expect(pieces('😀'.repeat(5), 2)).toEqual(['😀😀', '😀😀', '😀'])
  })
  test('grown or corrected text continues; other words do not', () => {
    expect(continues('I think we shoud', 'I think we should go')).toBe(true)
    expect(continues('the first item is done', 'the first item was done today')).toBe(true)
    expect(continues('会議を始め', '会議を始めましょう')).toBe(true)
    expect(continues('Let us start with the schedule.', 'Good morning, everyone here')).toBe(false)
  })
})

describe('turns', () => {
  test('an unchanged page gives nothing', () => {
    const tracker = new TurnTracker(1, 0)
    const entries = [entry('Alex Example', 'Hello.')]
    expect(tracker.read(entries, 1000)).toHaveLength(1)
    expect(tracker.read(entries, 2000)).toEqual([])
  })

  test('the start goes back by the time the first words take, never before the floor', () => {
    const tracker = new TurnTracker(1, 9_000)
    const long = 'A sentence that shows up whole.'
    expect(tracker.read([entry('Alex Example', long)], 20_000)).toMatchObject([{ startAt: 20_000 - long.length * 60, endAt: 20_000 }])
    expect(new TurnTracker(1, 19_500).read([entry('Alex Example', long)], 20_000)).toMatchObject([{ startAt: 19_500 }])
  })

  test('a name that arrives after the text keeps the time of the text', () => {
    const tracker = new TurnTracker(1, 0)
    const node = {}
    expect(tracker.read([{ node, name: '', text: 'Hi' }], 1_000)).toEqual([])
    expect(tracker.read([{ node, name: 'Alex Example', text: 'Hi' }], 5_000)).toMatchObject([{ startAt: 880, endAt: 5_000 }])
  })

  test('an element used again for other words opens a turn and keeps the first', () => {
    const tracker = new TurnTracker(1, 0)
    const node = {}
    tracker.read([{ node, name: 'Alex Example', text: 'Let us start with the schedule.' }], 1_000)
    expect(texts(tracker.read([{ node, name: 'Alex Example', text: 'Good morning, everyone here' }], 9_000))).toEqual(['2 Alex Example: Good morning, everyone here'])
    expect(texts(tracker.read([{ node, name: 'Sam Sample', text: 'Good morning, everyone here' }], 9_500))).toEqual(['3 Sam Sample: Good morning, everyone here'])
  })

  test('texts that move between the same elements are not said again', () => {
    const tracker = new TurnTracker(1, 0)
    const [a, b] = [{}, {}]
    tracker.read([{ node: a, name: 'Alex Example', text: 'First sentence here.' }, { node: b, name: 'Sam Sample', text: 'Second one.' }], 1_000)
    const changed = tracker.read([{ node: a, name: 'Sam Sample', text: 'Second one.' }, { node: b, name: 'Alex Example', text: 'Third thing to say.' }], 2_000)
    expect(texts(changed)).toEqual(['3 Alex Example: Third thing to say.'])
  })

  test('scrolling back shows older captions without repeating them', () => {
    const tracker = new TurnTracker(1, 0)
    const [one, two, three] = [entry('Alex Example', 'One here.'), entry('Sam Sample', 'Two here.'), entry('Alex Example', 'Three here.')]
    tracker.read([one], 1_000)
    tracker.read([two, three], 2_000)
    expect(tracker.read([entry('Alex Example', 'One here.'), two, three], 3_000)).toEqual([])
    expect(texts(tracker.read([two, three, entry('Sam Sample', 'Four here.')], 4_000))).toEqual(['4 Sam Sample: Four here.'])
  })

  test('another copy of the script goes on from the stored turns', () => {
    const first = new TurnTracker(1, 0)
    const stored = [...first.read([entry('Alex Example', 'One here.')], 1_000), ...first.read([entry('Alex Example', 'One here.'), entry('Sam Sample', 'Two')], 2_000)]
    const second = new TurnTracker(3, 0, stored)
    const changed = second.read([entry('Alex Example', 'One here.'), entry('Sam Sample', 'Two and more'), entry('Alex Example', 'Three.')], 3_000)
    expect(texts(changed)).toEqual(['2 Sam Sample: Two and more', '3 Alex Example: Three.'])
  })

  test('what was on the page while nothing was read is skipped, also when it grows', () => {
    const tracker = new TurnTracker(1, 0)
    const [old, fresh] = [entry('Alex Example', 'Said while off'), entry('Sam Sample', 'Said after.')]
    tracker.skip([old], 5_000)
    expect(texts(tracker.read([{ ...old, text: 'Said while off, and more' }, fresh], 6_000))).toEqual(['1 Sam Sample: Said after.'])
  })

  test('a list longer than what is remembered repeats nothing', () => {
    const tracker = new TurnTracker(1, 0)
    const entries = Array.from({ length: 400 }, (_, i) => entry('Alex Example', `Sentence number ${i}.`))
    let count = 0
    for (let i = 1; i <= entries.length; i += 1) count += tracker.read(entries.slice(0, i), i * 1000).length
    expect(count + tracker.read(entries, 500_000).length).toBe(400)
  })
})

describe('a caption that rolls', () => {
  const FIRST = 'We start with the schedule of the next weeks and the people who are going to be away during them, one team after another.'
  const node = {}
  const shows = (text: string) => [{ node, name: 'Alex Example', text, rolls: true }]
  const after = (...texts: string[]) => {
    const tracker = new TurnTracker(1, 0)
    return texts.map((text, i) => tracker.read(shows(text), 1_000 * (i + 1))).at(-1)?.map((turn) => turn.text)
  }
  /** Another page script, with only the stored turn. */
  const replaced = (text: string) => new TurnTracker(2, 0, [{ seq: 1, name: 'Alex Example', text: FIRST, startAt: 0, endAt: 1_000 }]).read(shows(text), 2_000).map((turn) => turn.text)

  test.each([
    ['grows', `${FIRST} And more.`, `${FIRST} And more.`],
    ['drops its head', `${FIRST.slice(10)} And more.`, `${FIRST} And more.`],
    ['drops its head and has its last words recognized anew', `${FIRST.slice(10, -5)}there.`, `${FIRST.slice(0, -5)}there.`],
    ['is corrected from its first word on', `we start, ${FIRST.slice(9)}`, `we start, ${FIRST.slice(9)}`],
  ])('that %s', (_, shown, whole) => {
    expect(after(FIRST, shown)).toEqual([whole])
  })

  test('keeps what it had dropped when a later word is corrected', () => {
    expect(after(FIRST, `${FIRST.slice(30)} And mor`, `${FIRST.slice(30)} And more.`)).toEqual([`${FIRST} And more.`])
  })

  test('read by another script: the same words add nothing, and unknown ones follow what is stored', () => {
    expect(replaced(FIRST.slice(-31))).toEqual([FIRST])
    expect(replaced(`${FIRST.slice(40)} More.`)).toEqual([`${FIRST} More.`])
    expect(replaced('So the next one is the schedule of the weeks.')).toEqual([`${FIRST} So the next one is the schedule of the weeks.`])
  })

  test('read by another script while still short: it is only corrected', () => {
    const tracker = new TurnTracker(2, 0, [{ seq: 1, name: 'Alex Example', text: 'And this', startAt: 0, endAt: 1_000 }])
    expect(tracker.read(shows('And this is the whole of it.'), 2_000).map((turn) => turn.text)).toEqual(['And this is the whole of it.'])
  })

  test('without the mark the caption is what the page shows', () => {
    const tracker = new TurnTracker(1, 0)
    const plain = (text: string) => [{ node, name: 'Alex Example', text }]
    tracker.read(plain(FIRST), 1_000)
    expect(tracker.read(plain(FIRST.slice(10)), 2_000).map((turn) => turn.text)).toEqual([FIRST.slice(10)])
  })
})

