// @vitest-environment jsdom
import { readFileSync } from 'node:fs'
import { JSDOM } from 'jsdom'
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest'
import en from '../../_locales/en/messages.json'
import pt from '../../_locales/pt_BR/messages.json'
import type { State } from '../../src/background/service.ts'
import { meet } from '../../src/sites/meet.ts'

// The two pages as the browser runs them, with the worker's answers made here.

type Entry = { message: string }
const text = (key: keyof typeof en, value = '') => (en as Record<string, Entry>)[key]?.message.replace('$VALUE$', value) ?? ''
const NAME = 'A meeting site'
const site = { id: 'site', name: NAME, origins: ['https://site.example.com/*'], enabled: false, allowed: false, captions: false }
const connection = { origin: 'https://eclume.example.com', server: 'eclume', account: 'a0@example.com', rejected: false, allowed: true }
let state: State
let reply: (message: { type: string; [key: string]: unknown }) => unknown
let request: (wanted?: object) => Promise<boolean>
const sent: unknown[] = []

beforeEach(() => {
  vi.resetModules()
  vi.useFakeTimers({ toFake: ['setInterval'] })
  sent.length = 0
  state = { connection, sites: [site], call: null, tracks: [], outcomes: [], app: null }
  reply = () => ({ ok: true })
  request = async () => true
  vi.stubGlobal('chrome', {
    i18n: { getUILanguage: () => 'en', getMessage: (key: keyof typeof en, values: string[] = []) => text(key, values[0]) },
    runtime: {
      openOptionsPage: () => undefined,
      sendMessage: async (message: { type: string }) => {
        if (message.type === 'ui/state') return state
        sent.push(message)
        return reply(message)
      },
    },
    permissions: { request: (wanted: object) => request(wanted) },
    tabs: { query: async () => [{ id: 1 }], create: () => undefined },
  })
})
afterEach(() => vi.useRealTimers())

async function open(page: 'popup' | 'settings', shows = NAME) {
  const { body } = new JSDOM(readFileSync(`src/ui/${page}.html`, 'utf8')).window.document
  body.querySelector('script')?.remove()
  document.body.replaceChildren(...Array.from(body.children, (node) => document.importNode(node, true)))
  await import(`../../src/ui/${page}.ts`)
  await vi.waitFor(() => expect(document.body.textContent).toContain(shows))
}
const button = (name: string) => [...document.querySelectorAll('button')].find((b) => b.textContent === name)

test('a refused permission: the site stays off, says why, and nothing is stored', async () => {
  request = async () => false
  await open('settings')
  document.querySelector<HTMLInputElement>('#site-site')?.click()
  await vi.waitFor(() => expect(document.body.textContent).toContain(text('site_refused', NAME)))
  expect(document.querySelector<HTMLInputElement>('#site-site')?.checked).toBe(false)
  expect(sent).toEqual([])
})

test('turning Meet on asks the browser for meet.google.com alone', async () => {
  const asked: unknown[] = []
  request = async (wanted) => Boolean(asked.push(wanted))
  state = { ...state, sites: [{ ...site, id: meet.id, name: meet.name, origins: meet.origins }] }
  await open('settings', meet.name)
  expect(asked).toEqual([])
  document.querySelector<HTMLInputElement>(`#site-${meet.id}`)?.click()
  await vi.waitFor(() => expect(sent).toEqual([{ type: 'ui/site', site: 'meet', enabled: true }]))
  expect(asked).toEqual([{ origins: ['https://meet.google.com/*'] }])
})

test('telling the desktop app is asked at the press, and what does not answer is said', async () => {
  const asked: unknown[] = []
  request = async (wanted) => {
    state = { ...state, app: { allowed: true, found: null } }
    return Boolean(asked.push(wanted))
  }
  reply = () => {
    state = { ...state, app: { allowed: true, found: false } }
    return { error: 'no-app' }
  }
  state = { ...state, app: { allowed: false, found: null } }
  await open('settings')
  expect(asked).toEqual([])
  document.querySelector<HTMLInputElement>('#app')?.click()
  await vi.waitFor(() => expect(sent).toEqual([{ type: 'ui/app' }]))
  expect(asked).toEqual([{ permissions: ['nativeMessaging'] }])
  expect(document.body.textContent).toContain(text('app_waiting'))
  vi.advanceTimersByTime(1_000)
  await vi.waitFor(() => expect(document.body.textContent).toContain(text('error_no_app')))
})

test.each([[{ allowed: false, found: null }, true], [{ allowed: true, found: true }, false], [null, false]] as const)('the popup asks for the desktop app only where it is there to allow: %j', async (app, asks) => {
  state = { ...state, app }
  await open('popup')
  expect(document.body.textContent?.includes(text('app_ask'))).toBe(asks)
})

test('the popup says when what was read of a call could not be deleted, and stops saying it after the next press', async () => {
  state = { ...state, call: { id: 'c', site: 'site', title: 'Weekly', turns: 2, capturing: true, off: false, reading: 'reading' } }
  reply = (message) => (message['action'] === 'erase' ? { error: 'nothing-kept' } : { ok: true })
  await open('popup')
  button(text('erase'))?.click()
  button(text('confirm_delete'))?.click()
  await vi.waitFor(() => expect(document.body.textContent).toContain(text('error_nothing_kept')))
  expect(sent).toEqual([{ type: 'ui/call', call: 'c', action: 'erase' }])
  button(text('badge_turn_off'))?.click()
  await vi.waitFor(() => expect(document.body.textContent).not.toContain(text('error_nothing_kept')))
})

test('the popup says when the worker could not save a choice', async () => {
  state = { ...state, call: { id: 'c', site: 'site', title: 'Weekly', turns: 2, capturing: true, off: false, reading: 'reading' } }
  reply = () => ({ error: 'failed' })
  await open('popup')
  button(text('badge_turn_off'))?.click()
  await vi.waitFor(() => expect(document.body.textContent).toContain(text('error_failed')))
})

describe.each(['settings', 'popup'] as const)('a choice for a site that could not be saved, in the %s', (page) => {
  const box = (id = 'enabled') => {
    const label = id === 'enabled' ? text('site_on', NAME) : text('site_captions')
    return [...document.querySelectorAll('label')].find((l) => l.textContent === label)?.querySelector('input') as HTMLInputElement
  }
  const save = (message: Record<string, unknown>) => {
    const { enabled = state.sites[0]?.enabled, captions = state.sites[0]?.captions } = message
    state = { ...state, sites: [{ ...site, allowed: true, enabled: enabled === true, captions: captions === true }] }
    return { ok: true }
  }
  const failures = [['it says so', () => ({ error: 'failed' })], ['the worker does not answer', () => Promise.reject(new Error('no worker'))]] as const
  beforeEach(() => save({ enabled: true, captions: false }))

  test.each(failures)('turned off and %s: the box says what is stored, and the choice stays there as not saved', async (_, failure) => {
    reply = failure
    await open(page)
    // The second press fails too: nothing on the page changes with it.
    for (const times of [1, 2]) {
      box().click()
      await vi.waitFor(() => expect(sent).toHaveLength(times))
      await vi.waitFor(() => expect(document.body.textContent).toContain(text('unsaved_off')))
      await new Promise((resolve) => setTimeout(resolve, 20))
      expect(box().checked).toBe(true)
    }
    await vi.advanceTimersByTimeAsync(3_000)
    expect(document.body.textContent).toContain(text('unsaved_off'))
    reply = save
    button(text('retry'))?.click()
    await vi.waitFor(() => expect(box().checked).toBe(false))
    await vi.waitFor(() => expect(document.body.textContent).not.toContain(text('unsaved_off')))
    expect(sent.at(-1)).toEqual({ type: 'ui/site', site: 'site', enabled: false })
  })

  test('while the worker has not answered, the box says what is stored', async () => {
    reply = () => new Promise(() => undefined)
    await open(page)
    box().click()
    await vi.waitFor(() => expect(sent).toHaveLength(1))
    expect(box().checked).toBe(true)
  })

  test('nor could what is stored be read: it is said all the same', async () => {
    await open(page)
    reply = () => ({ error: 'failed' })
    const runtime = chrome.runtime as unknown as { sendMessage: (message: { type: string }) => Promise<unknown> }
    const real = runtime.sendMessage
    runtime.sendMessage = async (message) => (message.type === 'ui/state' ? { error: 'failed' } : real(message))
    box().click()
    await vi.waitFor(() => expect(document.body.textContent).toContain(text('unsaved_off')))
    expect(box().checked).toBe(true)
  })

  test('turned on: the same, and choosing again what is stored ends it', async () => {
    save({ enabled: false })
    reply = () => ({ error: 'failed' })
    await open(page)
    box().click()
    await vi.waitFor(() => expect(document.body.textContent).toContain(text('unsaved_on')))
    expect(box().checked).toBe(false)
    reply = save
    box().click()
    await vi.waitFor(() => expect(box().checked).toBe(true))
    await vi.waitFor(() => expect(document.body.textContent).not.toContain(text('unsaved_on')))
  })

  test('saved, and only what came after it failed: it is not said to be unsaved', async () => {
    reply = (message) => {
      save(message)
      return { error: 'failed' }
    }
    await open(page)
    box().click()
    await vi.waitFor(() => expect(box().checked).toBe(false))
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(document.body.textContent).not.toContain(text('unsaved_off'))
  })

  if (page === 'settings') test('the captions option too', async () => {
    reply = () => ({ error: 'failed' })
    await open(page)
    box('captions').click()
    await vi.waitFor(() => expect(document.body.textContent).toContain(text('unsaved_on')))
    expect(box('captions').checked).toBe(false)
    expect(box().checked).toBe(true)
    reply = save
    button(text('retry'))?.click()
    await vi.waitFor(() => expect(box('captions').checked).toBe(true))
    expect(sent.at(-1)).toEqual({ type: 'ui/site', site: 'site', captions: true })
  })
})

describe('something else that could not be saved', () => {
  const track = { id: 't', title: 'Weekly', startedAt: 0, turns: 1, problem: 'refused' as const, stopped: true, deleting: false, nextAt: 0, other: null }
  const failures = [['the worker says so', () => ({ error: 'failed' })], ['the worker does not answer', () => Promise.reject(new Error('no worker'))]] as const
  const failed = () => document.body.textContent?.split(text('error_failed')).length ?? 0

  describe.each(['settings', 'popup'] as const)('in the %s', (page) => {
    describe.each(failures)('%s', (_, failure) => {
      test.each([['retry', { action: 'retry' }], ['delete', { action: 'delete' }], ['forget', { action: 'forget' }]] as const)('%s: an error line, the call stays as it is stored, and the next press ends it', async (what, sends) => {
        state = { ...state, tracks: [{ ...track, deleting: what === 'forget' }] }
        reply = failure
        await open(page)
        const go = async () => {
          button(text(what))?.click()
          if (what === 'delete') button(text('confirm_delete'))?.click()
          if (what === 'forget') button(text('confirm_forget'))?.click()
          await new Promise((resolve) => setTimeout(resolve, 10))
        }
        await go()
        await vi.waitFor(() => expect(document.body.textContent).toContain(text('error_failed')))
        expect(failed()).toBe(2)
        await vi.advanceTimersByTimeAsync(3_000)
        expect(document.body.textContent).toContain(text('error_failed'))
        expect(document.body.textContent).toContain('Weekly')
        expect(sent).toEqual([{ type: 'ui/track', track: 't', ...sends }])
        reply = () => ({ ok: true })
        await go()
        await vi.waitFor(() => expect(document.body.textContent).not.toContain(text('error_failed')))
      })
    })

    test('the page opens while what is stored cannot be read: it says so, and shows it when it can', async () => {
      const real = state
      state = { error: 'failed' } as unknown as State
      await open(page, text('error_unreadable'))
      expect(document.body.textContent).not.toContain(NAME)
      state = real
      await vi.advanceTimersByTimeAsync(1_000)
      await vi.waitFor(() => expect(document.body.textContent).toContain(NAME))
      expect(document.body.textContent).not.toContain(text('error_unreadable'))
      // And it stops being readable with the page open: what was known stays.
      state = { error: 'failed' } as unknown as State
      await vi.advanceTimersByTimeAsync(1_000)
      await vi.waitFor(() => expect(document.body.textContent).toContain(text('error_unreadable')))
      expect(document.body.textContent).toContain(NAME)
    })
  })

  test.each(failures)('disconnecting, and %s: an error line in the settings, still connected, until it is done', async (_, failure) => {
    reply = failure
    await open('settings')
    button(text('disconnect'))?.click()
    await vi.waitFor(() => expect(document.querySelector('#status')?.textContent).toContain(text('error_failed')))
    expect(document.querySelector('#status')?.textContent).toContain(connection.origin)
    expect(button(text('disconnect'))).toBeDefined()
    state = { ...state, connection: null }
    await vi.advanceTimersByTimeAsync(1_000)
    await vi.waitFor(() => expect(document.querySelector('#status')?.textContent).toBe(text('not_connected')))
  })
})

test('connecting to another server takes away the error of a disconnect that was not saved', async () => {
  let failing = true
  reply = (message) => {
    if (message.type === 'ui/disconnect' && failing) return { error: 'failed' }
    if (message.type === 'ui/connect') state = { ...state, connection: { ...connection, origin: String(message['address']) } }
    return { ok: true }
  }
  await open('settings')
  button(text('disconnect'))?.click()
  await vi.waitFor(() => expect(document.body.textContent).toContain(text('error_failed')))
  failing = false
  const form = document.querySelector('details.change form') as HTMLFormElement
  ;(form.querySelector('#address') as HTMLInputElement).value = 'https://other.example.com'
  ;(form.querySelector('#token') as HTMLInputElement).value = 'eclp_x'
  form.dispatchEvent(new window.Event('submit', { cancelable: true }))
  await vi.waitFor(() => expect(document.body.textContent).toContain('https://other.example.com'))
  await vi.waitFor(() => expect(document.body.textContent).not.toContain(text('error_failed')))
})

// Right after the install the browser can answer every text with an empty string, for as long as the page lives.
describe.each([['en', en], ['pt-BR', pt]] as const)('a browser that returns no translations, in %s', (language, catalog) => {
  beforeEach(() => {
    const i18n = chrome.i18n as unknown as Record<string, unknown>
    i18n['getUILanguage'] = () => language
    i18n['getMessage'] = () => ''
  })
  const word = (key: keyof typeof en, value = '') => (catalog as Record<string, Entry>)[key]?.message.replace('$VALUE$', value) ?? ''

  test('the settings page has its texts', async () => {
    state = { ...state, connection: null }
    await open('settings', word('connect'))
    expect(document.querySelector('#server-heading')?.textContent).toBe(word('connection'))
    expect([...document.querySelectorAll('label')].map((label) => label.textContent)).toContain(word('address'))
    expect(button(word('connect'))).toBeDefined()
    expect(document.body.textContent).toContain(word('not_connected'))
  })

  test('the popup has its texts', async () => {
    await open('popup', word('site_on', NAME))
    expect(document.body.textContent).toContain(word('connected_to', connection.origin))
    expect(button(word('open_settings'))).toBeDefined()
  })
})
