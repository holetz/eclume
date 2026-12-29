import { expect, test } from 'vitest'
import { type Sender, from, pageMessage, uiMessage } from '../../src/background/messages.ts'

const self = { id: 'me', origin: 'chrome-extension://me' }
const page: Sender = { id: 'me', origin: 'https://teams.microsoft.com', frameId: 0, documentId: 'd', tab: { id: 7 } }

test('who sent it comes from the browser, never from the message', () => {
  expect(from(page, self)).toMatchObject({ kind: 'page', tabId: 7, documentId: 'd' })
  expect(from({ id: 'me', origin: self.origin, tab: { id: 3 } }, self)).toEqual({ kind: 'ui' })
  const refused: Sender[] = [
    { ...page, id: 'other' },
    { ...page, id: undefined },
    { ...page, origin: 'https://example.com' },
    { ...page, origin: undefined },
    { ...page, origin: 'null' },
    { ...page, frameId: 3 },
    { ...page, tab: undefined },
    { ...page, documentId: undefined },
    { id: 'other', origin: 'chrome-extension://other' },
  ]
  for (const sender of refused) expect(from(sender, self)).toBeNull()
})

const turn = { seq: 1, name: 'Alex Example', text: 'Hi', startAt: 1, endAt: 2 }
const report = { type: 'call/report', call: 'c', epoch: 1, turns: [turn], title: 'T', reading: 'reading', captionsSeen: true }

test('the shape of a page message', () => {
  expect(pageMessage(report)).toEqual(report)
  expect(pageMessage({ ...report, extra: 1, turns: [{ ...turn, name: ' Alex\u0000 Example ', secret: 1 }] })).toEqual(report)
  const start = { type: 'call/start', joined: 1, choice: { off: true, at: 2 }, since: null }
  for (const message of [start, { ...start, joined: null, choice: null, since: 3 }, { ...start, type: 'call/off' }, { ...report, type: 'call/end', at: 4, sure: false, choice: start.choice }, { type: 'call/left', at: 4, sure: true, choice: null }]) expect(pageMessage(message)).toEqual(message)
  const wrong: unknown[] = [
    { ...start, choice: { off: 'yes', at: 2 } }, { ...start, choice: { off: true } }, { ...start, choice: true }, { ...start, choice: undefined }, { ...start, since: 'x' }, { ...start, joined: true },
    { ...report, type: 'call/end', at: 4, sure: true }, { ...report, type: 'call/end', sure: true, choice: null }, { ...report, type: 'call/end', at: 4, choice: null },
    null, 'call/start', {}, { type: 'ui/state', tabId: 1 }, { type: 'call/start' },
    { ...report, turns: 'x' }, { ...report, turns: Array(100_001).fill(turn) }, { ...report, turns: [{ ...turn, seq: -1 }] },
    { ...report, turns: [{ ...turn, endAt: Infinity }] }, { ...report, turns: [{ ...turn, endAt: 0 }] }, { ...report, turns: [{ ...turn, name: '' }] },
    { ...report, reading: 'other' }, { ...report, epoch: '1' }, { ...report, call: 'x'.repeat(65) }, { ...report, title: 5 },
    { ...report, type: 'call/end' }, { type: 'call/left', at: 4, sure: true }, { type: 'call/left', sure: true, choice: null }, { type: 'call/left', at: 4, choice: null },
  ]
  for (const message of wrong) expect(pageMessage(message)).toBeNull()
})

test('a page message is never a message of the interface, and the reverse', () => {
  for (const type of ['ui/connect', 'ui/disconnect', 'ui/site', 'ui/call', 'ui/track']) expect(pageMessage({ type, address: '', code: '', token: '', site: '', call: '', track: '', action: 'delete' })).toBeNull()
  expect(uiMessage(report)).toBeNull()
  expect(uiMessage({ type: 'ui/track', track: 'x', action: 'send' })).toBeNull()
  expect(uiMessage({ type: 'ui/connect', address: 'a', code: 'b' })).toBeNull()
})
