// @vitest-environment jsdom
import { readFileSync } from 'node:fs'
import { JSDOM } from 'jsdom'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import en from '../../_locales/en/messages.json'
import type { State } from '../../src/background/service.ts'

// The two pages as the browser runs them, with the worker's answers made here.

type Entry = { message: string }
const text = (key: keyof typeof en, value = '') => (en as Record<string, Entry>)[key]?.message.replace('$VALUE$', value) ?? ''
const NAME = 'A meeting site'
const site = { id: 'site', name: NAME, origins: ['https://site.example.com/*'], enabled: false, allowed: false, captions: false }
const connection = { origin: 'https://eclume.example.com', server: 'eclume', account: 'a0@example.com', rejected: false, allowed: true }
let state: State
let reply: (message: { type: string; [key: string]: unknown }) => unknown
let request: () => Promise<boolean>
const sent: unknown[] = []

beforeEach(() => {
  vi.resetModules()
  vi.useFakeTimers({ toFake: ['setInterval'] })
  sent.length = 0
  state = { connection, sites: [site], call: null, tracks: [], outcomes: [] }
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
    permissions: { request: () => request() },
    tabs: { query: async () => [{ id: 1 }], create: () => undefined },
  })
})
afterEach(() => vi.useRealTimers())

async function open(page: 'popup' | 'settings') {
  const { body } = new JSDOM(readFileSync(`src/ui/${page}.html`, 'utf8')).window.document
  body.querySelector('script')?.remove()
  document.body.replaceChildren(...Array.from(body.children, (node) => document.importNode(node, true)))
  await import(`../../src/ui/${page}.ts`)
  await vi.waitFor(() => expect(document.body.textContent).toContain(NAME))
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
