import type { Turn } from '../core/model.ts'
import type { Choice, Report, Start } from '../core/calls.ts'
import { clean } from '../core/text.ts'
import { siteOf } from '../sites/registry.ts'
import type { Site } from '../sites/adapter.ts'

/**
 * From the page script. The page itself has no way to send any of these. `sure` is false when the controls of
 * the call only went away: it may go on in another window.
 */
export type PageMessage =
  | ({ type: 'call/start' } & Start)
  | ({ type: 'call/report'; call: string } & Report)
  | ({ type: 'call/end'; call: string; at: number; sure: boolean; choice: Choice | null } & Report)
  | ({ type: 'call/off' } & Start)
  /** The page left a call whose start was never answered, so it has no id for it. */
  | { type: 'call/left'; at: number; sure: boolean; choice: Choice | null }

/** From the popup and the settings page. */
export type UiMessage =
  | { type: 'ui/state'; tabId: number | null }
  | { type: 'ui/connect'; address: string; code: string; token: string }
  | { type: 'ui/disconnect' }
  /** Asks the desktop app for an answer, after the person allowed it. */
  | { type: 'ui/app' }
  | { type: 'ui/site'; site: string; enabled?: boolean; captions?: boolean }
  | { type: 'ui/call'; call: string; action: 'on' | 'off' | 'erase' }
  | { type: 'ui/track'; track: string; action: 'retry' | 'delete' | 'forget' }

// A day of speech still fits, in one report or in one caption: none is refused for what was said.
export const MAX_TURNS = 100_000
const MAX_TEXT = 1_000_000
const READINGS = ['reading', 'captions-off', 'no-captions', 'no-names'] as const

type Fields = Record<string, unknown>

function fields(value: unknown): Fields | null {
  return typeof value === 'object' && value !== null ? (value as Fields) : null
}
const text = (value: unknown, max: number): value is string => typeof value === 'string' && value.length <= max
const moment = (value: unknown): value is number => typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
const bool = (value: unknown): value is boolean => typeof value === 'boolean'

function turn(value: unknown): Turn | null {
  const v = fields(value)
  if (!v || !text(v['name'], MAX_TEXT) || !text(v['text'], MAX_TEXT) || !moment(v['seq']) || !moment(v['startAt']) || !moment(v['endAt'])) return null
  const name = clean(v['name'])
  const said = clean(v['text'])
  if (!name || !said || v['endAt'] < v['startAt']) return null
  return { seq: v['seq'], name, text: said, startAt: v['startAt'], endAt: v['endAt'] }
}

function turns(value: unknown): Turn[] | null {
  if (!Array.isArray(value) || value.length > MAX_TURNS) return null
  const list = value.map(turn)
  return list.every((t) => t !== null) ? list : null
}

function report(v: Fields): Report | null {
  const reading = READINGS.find((r) => r === v['reading'])
  const list = turns(v['turns'])
  if (!list || !reading || !moment(v['epoch']) || !bool(v['captionsSeen'])) return null
  if (v['title'] !== null && !text(v['title'], MAX_TEXT)) return null
  return { epoch: v['epoch'], turns: list, title: v['title'] === null ? null : clean(v['title']) || null, reading, captionsSeen: v['captionsSeen'] }
}

function choice(value: unknown): Choice | null | undefined {
  if (value === null) return null
  const v = fields(value)
  return v && bool(v['off']) && moment(v['at']) ? { off: v['off'], at: v['at'] } : undefined
}

export function pageMessage(value: unknown): PageMessage | null {
  const v = fields(value)
  switch (v?.['type']) {
    case 'call/start':
    case 'call/off': {
      const { type, joined, since } = v
      const chosen = choice(v['choice'])
      if (chosen === undefined || !(joined === null || moment(joined)) || !(since === null || moment(since))) return null
      return { type, joined, choice: chosen, since }
    }
    case 'call/left': {
      const chosen = choice(v['choice'])
      return moment(v['at']) && bool(v['sure']) && chosen !== undefined ? { type: 'call/left', at: v['at'], sure: v['sure'], choice: chosen } : null
    }
    case 'call/report':
    case 'call/end': {
      const sent = report(v)
      if (!sent || !text(v['call'], 64)) return null
      if (v['type'] === 'call/report') return { type: 'call/report', call: v['call'], ...sent }
      const chosen = choice(v['choice'])
      return moment(v['at']) && bool(v['sure']) && chosen !== undefined ? { type: 'call/end', call: v['call'], at: v['at'], sure: v['sure'], choice: chosen, ...sent } : null
    }
    default:
      return null
  }
}

export function uiMessage(value: unknown): UiMessage | null {
  const v = fields(value)
  switch (v?.['type']) {
    case 'ui/state':
      return v['tabId'] === null || moment(v['tabId']) ? { type: 'ui/state', tabId: v['tabId'] } : null
    case 'ui/connect':
      return text(v['address'], 2048) && text(v['code'], 64) && text(v['token'], 512) ? { type: 'ui/connect', address: v['address'], code: v['code'], token: v['token'] } : null
    case 'ui/disconnect':
    case 'ui/app':
      return { type: v['type'] }
    case 'ui/site':
      return text(v['site'], 64) ? { type: 'ui/site', site: v['site'], ...(bool(v['enabled']) && { enabled: v['enabled'] }), ...(bool(v['captions']) && { captions: v['captions'] }) } : null
    case 'ui/call': {
      const action = (['on', 'off', 'erase'] as const).find((a) => a === v['action'])
      return text(v['call'], 64) && action ? { type: 'ui/call', call: v['call'], action } : null
    }
    case 'ui/track': {
      const action = (['retry', 'delete', 'forget'] as const).find((a) => a === v['action'])
      return text(v['track'], 64) && action ? { type: 'ui/track', track: v['track'], action } : null
    }
    default:
      return null
  }
}

export interface Sender {
  id?: string | undefined
  origin?: string | undefined
  url?: string | undefined
  frameId?: number | undefined
  documentId?: string | undefined
  tab?: { id?: number | undefined; incognito?: boolean } | undefined
}

export type From = { kind: 'ui' } | { kind: 'page'; site: Site; tabId: number; documentId: string }

/** Who sent a message, from what the browser says about the sender and never from the message. */
export function from(sender: Sender, self: { id: string; origin: string }): From | null {
  if (sender.id !== self.id || !sender.origin) return null
  if (sender.origin === self.origin) return { kind: 'ui' }
  const site = siteOf(sender.origin)
  if (!site || sender.frameId !== 0 || sender.tab?.id === undefined || !sender.documentId) return null
  return { kind: 'page', site, tabId: sender.tab.id, documentId: sender.documentId }
}
