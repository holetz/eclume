// @vitest-environment jsdom
import { readFileSync, readdirSync } from 'node:fs'
import { beforeEach, describe, expect, test, vi } from 'vitest'
import en from '../../_locales/en/messages.json'
import pt from '../../_locales/pt_BR/messages.json'
import type { State, TrackView } from '../../src/background/service.ts'
import { PageBadge } from '../../src/content/badge.ts'
import type { Problem } from '../../src/core/model.ts'
import { type Key, t } from '../../src/ui/text.ts'
import { callSection, connectionLine, outcomeSection, trackSection } from '../../src/ui/view.ts'

type Entry = { message: string; placeholders?: { value: { content: string } } }
const catalog = en as Record<string, Entry>

beforeEach(() => {
  vi.stubGlobal('chrome', {
    i18n: {
      getUILanguage: () => 'en',
      getMessage: (key: string, values: string[] = []) => (catalog[key]?.message ?? '').replace('$VALUE$', values[0] ?? ''),
    },
  })
})

const track = (over: Partial<TrackView> = {}): TrackView => ({ id: 't', title: 'Weekly', startedAt: 0, turns: 3, problem: null, stopped: false, deleting: false, nextAt: 0, other: null, ...over })
const state = (over: Partial<State> = {}): State => ({
  connection: { origin: 'https://eclume.example.com', server: 'eclume', account: 'a0@example.com', rejected: false, allowed: true },
  sites: [], call: null, tracks: [], outcomes: [], ...over,
})
const press = (root: Element | null, text: string) => [...(root?.querySelectorAll('button') ?? [])].find((b) => b.textContent === text)?.click()

describe('texts', () => {
  test('both languages have the same keys and values', () => {
    expect(Object.keys(pt)).toEqual(Object.keys(en))
    for (const [key, entry] of Object.entries(pt as Record<string, Entry>)) {
      expect(entry.message.length, key).toBeGreaterThan(0)
      expect(entry.message.includes('$VALUE$'), key).toBe(catalog[key]?.message.includes('$VALUE$'))
      expect(entry.placeholders, key).toEqual(catalog[key]?.placeholders)
    }
  })

  test('every error, problem and outcome of the code has its text', () => {
    const source = readFileSync('src/background/service.ts', 'utf8') + readFileSync('src/core/model.ts', 'utf8')
    const names = (type: string) => [...(new RegExp(`type ${type} =([^\\n]*(?:\\n  \\|[^\\n]*)*)`).exec(source)?.[1] ?? '').matchAll(/'([^']+)'/g)].map((m) => m[1]?.replaceAll('-', '_'))
    expect(names('ConnectError').length).toBeGreaterThan(10)
    for (const name of names('ConnectError')) expect(catalog, name).toHaveProperty(`error_${name}`)
    for (const name of names('UiError')) expect(catalog, name).toHaveProperty(`error_${name}`)
    for (const name of names('Problem')) expect(catalog, name).toHaveProperty(`problem_${name}`)
    for (const name of ['sent', 'sent_without_captions', 'nothing_read']) expect(catalog).toHaveProperty(`outcome_${name}`)
  })

  test('no text is left unused', () => {
    const files = readdirSync('src', { recursive: true, encoding: 'utf8' }).filter((f) => f.endsWith('.ts'))
    const source = files.map((f) => readFileSync(`src/${f}`, 'utf8')).join('\n')
    const dynamic = /^(error|problem|outcome|icon)_|^badge_(captions_off|no_captions|no_names)$/
    expect(Object.keys(en).filter((key) => !dynamic.test(key) && !source.includes(`'${key}'`) && !source.includes(`__MSG_${key}__`))).toEqual([])
  })
})

describe('what a person sees', () => {
  test.each(['network', 'busy', 'rejected', 'track_limit', 'too_large', 'refused', 'closed', 'permission'] satisfies Problem[])('a call held by %s has its reason, retry and delete', (problem) => {
    const send = vi.fn(async () => undefined)
    const draw = () => trackSection(state({ tracks: [track({ problem })] }), send, () => undefined)
    expect(draw()?.textContent).toContain(t(`problem_${problem}`))
    press(draw(), t('retry'))
    expect(send).toHaveBeenLastCalledWith({ type: 'ui/track', track: 't', action: 'retry' })
    // Deleting takes two presses.
    press(draw(), t('delete'))
    expect(send).toHaveBeenCalledTimes(1)
    press(draw(), t('confirm_delete'))
    expect(send).toHaveBeenLastCalledWith({ type: 'ui/track', track: 't', action: 'delete' })
  })

  test('a call of another server names it and offers no sending', () => {
    const section = trackSection(state({ tracks: [track({ other: 'https://old.example.com' })] }), async () => undefined, () => undefined)
    expect(section?.textContent).toContain('https://old.example.com')
    expect(section?.textContent).not.toContain(t('retry'))
  })

  test('a call of another account at the same server says so, and not to connect to the server it is connected to', () => {
    const here = state().connection?.origin ?? ''
    const text = trackSection(state({ tracks: [track({ other: here })] }), async () => undefined, () => undefined)?.textContent
    expect(text).toContain(t('track_other_account', here))
    expect(text).not.toContain(t('track_other', here))
  })

  test.each([{ other: 'https://old.example.com' }, { problem: 'busy' as const }, { problem: 'network' as const }])('a deletion that waits on the server can be given up: %j', (over) => {
    const send = vi.fn(async () => undefined)
    const draw = () => trackSection(state({ tracks: [track({ deleting: true, ...over })] }), send, () => undefined)
    if (over.other) expect(draw()?.textContent).toContain(t('track_deleting_other', over.other))
    press(draw(), t('forget'))
    expect(send).not.toHaveBeenCalled()
    press(draw(), t('confirm_forget'))
    expect(send).toHaveBeenLastCalledWith({ type: 'ui/track', track: 't', action: 'forget' })
  })

  test('a deletion on its way has nothing to press', () => {
    expect(trackSection(state({ tracks: [track({ deleting: true })] }), async () => undefined, () => undefined)?.querySelectorAll('button')).toHaveLength(0)
  })

  test('a title is text, never markup', () => {
    const title = '<img src=x onerror=alert(1)>'
    const call = { id: 'c', site: 'teams', title, turns: 1, capturing: true, off: false, reading: 'reading' as const }
    const full = state({ call, tracks: [track({ title })], outcomes: [{ id: 'o', call: 'c', uuid: null, key: '', platform: 'teams', title, endedAt: 0, result: 'sent' }] })
    const nodes = [callSection(full, async () => undefined, () => undefined), trackSection(full, async () => undefined, () => undefined), outcomeSection(full)]
    for (const node of nodes) {
      expect(node?.querySelector('img')).toBeNull()
      expect(node?.textContent).toContain(title)
    }
  })

  test('the connection says what is wrong with it', () => {
    const connection = state().connection as NonNullable<State['connection']>
    expect(connectionLine(state({ connection: null })).textContent).toBe(t('not_connected'))
    expect(connectionLine(state({ connection: { ...connection, rejected: true } })).textContent).toBe(t('connection_rejected'))
    expect(connectionLine(state({ connection: { ...connection, allowed: false } })).textContent).toBe(t('connection_blocked'))
  })
})

describe('the sign on the page', () => {
  const make = () => {
    const actions = { turn: vi.fn(), captions: vi.fn() }
    const attach = vi.spyOn(Element.prototype, 'attachShadow')
    const badge = new PageBadge(document, t as (key: Key) => string, actions)
    const root = attach.mock.results.at(-1)?.value as ShadowRoot
    return { actions, badge, root }
  }

  test('is closed to the page and ignores the presses a script makes', () => {
    const { actions, badge, root } = make()
    badge.show(document, { state: 'on', reason: null, reading: 'reading' })
    const host = document.querySelector('eclume-badge')
    expect(host?.shadowRoot).toBeNull()
    for (const button of root.querySelectorAll('button')) button.click()
    expect(actions.turn).not.toHaveBeenCalled()
    expect(actions.captions).not.toHaveBeenCalled()
  })

  test('offers nothing to turn off once the call is over and only its end is missing', () => {
    const { badge, root } = make()
    const toggle = () => [...root.querySelectorAll('button')].at(-1)?.style.getPropertyValue('display')
    badge.show(document, { state: 'problem', reason: null, reading: 'reading' })
    expect(toggle()).toBe('inline-block')
    badge.show(document, { state: 'problem', reason: null, reading: 'reading', over: true })
    expect(toggle()).toBe('none')
    badge.show(document, null)
  })

  test('says each state and comes back when the page removes it', () => {
    const { badge, root } = make()
    const says = (b: Parameters<PageBadge['show']>[1]) => {
      badge.show(document, b)
      return root.querySelector('div span:nth-child(2)')?.textContent
    }
    expect(says({ state: 'on', reason: null, reading: 'reading' })).toBe(t('badge_on'))
    expect(says({ state: 'off', reason: 'call', reading: 'reading' })).toBe(t('badge_off'))
    expect(says({ state: 'off', reason: 'disconnected', reading: 'reading' })).toBe(t('badge_disconnected'))
    expect(says({ state: 'problem', reason: null, reading: 'captions-off' })).toBe(t('badge_captions_off'))
    expect(says({ state: 'problem', reason: null, reading: 'no-names' })).toBe(t('badge_no_names'))
    expect(says({ state: 'problem', reason: null, reading: 'reading' })).toBe(t('badge_not_saved'))
    document.querySelector('eclume-badge')?.remove()
    says({ state: 'on', reason: null, reading: 'reading' })
    expect(document.querySelectorAll('eclume-badge')).toHaveLength(1)
    badge.show(document, null)
    expect(document.querySelector('eclume-badge')).toBeNull()
  })
})
