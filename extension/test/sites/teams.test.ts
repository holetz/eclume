import { JSDOM } from 'jsdom'
import { expect, test, vi } from 'vitest'
import { teams } from '../../src/sites/teams.ts'

// What only the Teams page has; what every site must do is in behaviour.ts.
const { adapter } = teams
const page = (body: string, title = 'Weekly | Microsoft Teams') => new JSDOM(`<!doctype html><title>${title}</title><body>${body}</body>`).window.document
const HANG_UP = '<button id="hangup-button"></button>'
const MORE = '<button id="callingButtons-showMoreBtn" aria-expanded="true"></button>'

test('the lobby and the join screen are not the call, even with a leave button', () => {
  expect(adapter.inCall(page(HANG_UP))).toBe(true)
  for (const mark of ['lobby-screen', 'lobby-waiting-screen', 'prejoin-join-button']) expect(adapter.inCall(page(`${HANG_UP}<div data-tid="${mark}"></div>`))).toBe(false)
  expect(adapter.inCall(page(''))).toBe(false)
})

test.each([
  ['Weekly | Microsoft Teams', 'Weekly'],
  ['(3) Weekly | Microsoft Teams', 'Weekly'],
  ['(9+) Weekly | Microsoft Teams', 'Weekly'],
  ['Microsoft Teams', null],
  ['Calendar | Weekly | Microsoft Teams', 'Weekly'],
  ['(5) Calendar | Weekly | Microsoft Teams', 'Weekly'],
  ['Calendário | Weekly | Microsoft Teams', 'Weekly'],
  ['Calendar | Microsoft Teams', null],
  ['(5) Calendar | Microsoft Teams', null],
  ['Calendar | Calendar | Microsoft Teams', 'Calendar'],
  ['Calendar |  | Microsoft Teams', null],
  ['Calendar | Weekly | Sample Org | Microsoft Teams', null],
  ['Chat | Sam Sample | Microsoft Teams', null],
  ['(3) Chat | Sam Sample - Sample Org | Microsoft Teams', null],
  ['Compact view of the meeting | Weekly | Microsoft Teams', null],
  ['Weekly', null],
])('title of a tab named %s', (name, title) => {
  expect(adapter.title(page(MORE, name))).toBe(title)
})

test('captions with a control inside the box and no caption yet are on', () => {
  expect(adapter.captions(page('<div data-tid="closed-caption-renderer-wrapper"><button></button></div>'))).toEqual({ on: true, entries: [] })
})

test('a control that already says on is not pressed', async () => {
  for (const state of ['data-tid="closed-captions-button-on"', 'aria-checked="true"', 'aria-pressed="true"']) {
    const doc = page(`${HANG_UP}<button id="closed-captions-button" ${state}></button>`)
    const press = vi.fn()
    doc.getElementById('closed-captions-button')?.addEventListener('click', press)
    await adapter.turnCaptionsOn(doc, () => true)
    expect(press).not.toHaveBeenCalled()
  }
})

test('captions inside the language menu are found, and the menu is left closed', async () => {
  const doc = page(`${HANG_UP}<button id="callingButtons-showMoreBtn" aria-expanded="false"></button>`)
  const more = doc.getElementById('callingButtons-showMoreBtn') as HTMLElement
  const press = vi.fn()
  more.addEventListener('click', () => {
    const open = more.getAttribute('aria-expanded') !== 'true'
    more.setAttribute('aria-expanded', String(open))
    if (!open) return
    const menu = doc.createElement('div')
    menu.id = 'LanguageSpeechMenuControl-id'
    menu.addEventListener('click', () => {
      const item = doc.createElement('div')
      item.id = 'closed-captions-button'
      item.addEventListener('click', press)
      doc.body.append(item)
    })
    doc.body.append(menu)
  })
  await adapter.turnCaptionsOn(doc, () => true)
  expect(press).toHaveBeenCalledTimes(1)
  expect(more.getAttribute('aria-expanded')).toBe('false')
})

test('nothing is pressed once the person changed their mind', async () => {
  const doc = page(`${HANG_UP}<button id="closed-captions-button"></button>`)
  const press = vi.fn()
  doc.getElementById('closed-captions-button')?.addEventListener('click', press)
  await adapter.turnCaptionsOn(doc, () => false)
  expect(press).not.toHaveBeenCalled()
})
