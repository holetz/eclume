import type { Tx } from './db.ts'
import type { Call, Platform, Reading, Turn } from './model.ts'
import { LIMITS, PART_BYTES, pack } from './pack.ts'
import { clip } from './text.ts'

/** What decides whether a site is read now, taken from the settings and the browser at each step. */
export interface Gate {
  /** Key of the connection, or null when there is none. */
  key: string | null
  /** The site is turned on and the browser still allows it. */
  open: boolean
  /** Turning captions on is allowed for the site. */
  captions: boolean
}

export interface Page {
  site: string
  platform: Platform
  tabId: number
  documentId: string
}

export type OffReason = 'call' | 'site' | 'disconnected'

/** What the page script is told after each message. */
export type CallReply =
  | { state: 'none'; reason: OffReason }
  /** The call is over for the worker: ask again. */
  | { state: 'gone' }
  | {
      state: 'on' | 'off'
      reason: OffReason | null
      call: string
      epoch: number
      floorAt: number
      nextSeq: number
      recent: Turn[]
      /** The call was off for some time: what is on the page may have been said then. */
      gap: boolean
      /** Turn captions on, now and only now. */
      turnCaptionsOn: boolean
    }

export interface Report {
  epoch: number
  turns: Turn[]
  title: string | null
  reading: Reading
  captionsSeen: boolean
}

const RECENT = 50
/** A page that says nothing for this long, with its tab still there, is taken as gone. */
export const SILENT_MS = 5 * 60_000

export async function callOf(tx: Tx, page: Pick<Page, 'tabId' | 'documentId'>): Promise<Call | undefined> {
  return (await tx.all('calls')).find((c) => c.tabId === page.tabId && c.documentId === page.documentId)
}

/**
 * The page entered a call, or another copy of the page script took over one already being read. `unsent`
 * is what the script read for a call the worker had already ended, as after the computer slept.
 */
export async function startCall(tx: Tx, page: Page, gate: Gate, unsent: Turn[], now: number): Promise<CallReply> {
  for (const other of await tx.all('calls')) {
    if (other.tabId === page.tabId && other.documentId !== page.documentId) await closeCall(tx, other, other.seenAt)
  }
  const open = await callOf(tx, page)
  if (open) return reply(tx, await settle(tx, open, gate, now), gate, true)
  if (gate.key === null) return { state: 'none', reason: 'disconnected' }
  if (!gate.open) return { state: 'none', reason: 'site' }
  const since = unsent.reduce((first, turn) => Math.min(first, turn.startAt), now)
  const call: Call = {
    ...page,
    id: crypto.randomUUID(),
    key: gate.key,
    title: null,
    startedAt: since,
    seenAt: now,
    aliveAt: now,
    off: false,
    capturing: true,
    pausedAt: 0,
    epoch: 1,
    floorAt: since,
    captionsHandled: false,
    reading: 'reading',
  }
  tx.put('calls', call)
  for (const turn of unsent) tx.put('turns', { ...turn, call: call.id })
  return reply(tx, call, gate, true)
}

/** Brings a call in line with what the person and the browser decided, and stores it. */
export async function settle(tx: Tx, call: Call, gate: Gate, now: number): Promise<Call> {
  const capturing = !call.off && gate.open && gate.key !== null
  if (gate.key !== null && gate.key !== call.key) {
    // Another server or account: what was read stays for the old one, and the call goes on for the new.
    await closeCall(tx, call, now)
    const next: Call = {
      ...call,
      id: crypto.randomUUID(),
      key: gate.key,
      title: null,
      startedAt: now,
      seenAt: now,
      capturing,
      pausedAt: now,
      epoch: call.epoch + 1,
      floorAt: now,
    }
    tx.put('calls', next)
    return next
  }
  if (capturing === call.capturing) return call
  const next: Call = capturing
    ? { ...call, capturing, epoch: call.epoch + 1, floorAt: now, seenAt: now }
    : { ...call, capturing, pausedAt: now, seenAt: now }
  tx.put('calls', next)
  return next
}

/** What the page read since its last message. An empty report is only a sign of life. */
export async function report(tx: Tx, id: string, page: Page, gate: Gate, sent: Report, now: number): Promise<CallReply> {
  const found = await callOf(tx, page)
  if (!found || found.id !== id) return { state: 'gone' }
  for (const turn of sent.turns) {
    // A report that crossed with the person's choice keeps only what was said before it.
    const before = turn.endAt <= found.pausedAt && turn.startAt >= found.startedAt
    if (before || (found.capturing && sent.epoch === found.epoch)) tx.put('turns', { ...turn, call: id })
  }
  let call = await settle(tx, found, gate, now)
  if (call.id !== id) return { state: 'gone' }
  const current = call.capturing && sent.epoch === call.epoch
  call = { ...call, aliveAt: now }
  if (current) {
    call.seenAt = now
    call.reading = sent.reading
    call.title = sent.title === null ? call.title : clip(sent.title, LIMITS.title)
    call.captionsHandled ||= sent.captionsSeen
  }
  tx.put('calls', call)
  return reply(tx, call, gate, false)
}

/** The page left the call at `at`, with what it read last. */
export async function endCall(tx: Tx, id: string, page: Page, gate: Gate, sent: Report, at: number, now: number): Promise<void> {
  await report(tx, id, page, gate, sent, now)
  const call = await callOf(tx, page)
  if (call?.id === id) await closeCall(tx, call, Math.min(Math.max(at, call.startedAt), now))
}

export async function turnCall(tx: Tx, call: Call, off: boolean, gate: Gate, now: number): Promise<void> {
  const next = { ...call, off }
  tx.put('calls', next)
  await settle(tx, next, gate, now)
}

/** Deletes what was read of an open call. It goes on from here if it is still on. */
export function eraseCall(tx: Tx, call: Call, now: number): void {
  tx.deleteOf('turns', call.id)
  tx.put('calls', { ...call, title: null, startedAt: now, seenAt: now, floorAt: now, pausedAt: now, epoch: call.epoch + 1 })
}

/** Turns a call into tracks to send. `endedAt` counts only while it was being read. */
export async function closeCall(tx: Tx, call: Call, endedAt: number): Promise<void> {
  const turns = await tx.of('turns', call.id)
  tx.delete('calls', call.id)
  tx.deleteOf('turns', call.id)
  if (turns.length === 0) {
    // Turned off before anything was said: there is nothing the person would want sent.
    if (!call.capturing) return
    if (call.title === null) return void tx.put('outcomes', { id: call.id, uuid: null, key: call.key, title: null, endedAt, result: 'nothing-read' })
  }
  for (const packed of pack({ startedAt: call.startedAt, endedAt: call.capturing ? endedAt : call.pausedAt }, turns)) {
    const id = crypto.randomUUID()
    packed.parts.forEach((part, i) => tx.put('parts', { track: id, number: i + 1, turns: part }))
    tx.put('tracks', {
      id,
      uuid: crypto.randomUUID(),
      key: call.key,
      platform: call.platform,
      title: call.title,
      startedAt: packed.startedAt,
      endedAt: packed.endedAt,
      parts: packed.parts.length,
      turns: packed.parts.reduce((sum, part) => sum + part.length, 0),
      started: false,
      opened: false,
      confirmed: 0,
      partBytes: PART_BYTES,
      attempts: 0,
      nextAt: 0,
      problem: null,
      stopped: false,
      deleting: false,
    })
  }
}

/** Ends the calls whose page is gone, at the last moment each was read. */
export async function reap(tx: Tx, tabs: Set<number>, now: number): Promise<void> {
  for (const call of await tx.all('calls')) {
    if (!tabs.has(call.tabId) || now - call.aliveAt > SILENT_MS) await closeCall(tx, call, call.seenAt)
  }
}

async function reply(tx: Tx, call: Call, gate: Gate, first: boolean): Promise<CallReply> {
  const turnCaptionsOn = call.capturing && gate.captions && !call.captionsHandled
  if (turnCaptionsOn) tx.put('calls', { ...call, captionsHandled: true })
  const turns = first ? (await tx.of('turns', call.id)).map(({ seq, name, text, startAt, endAt }) => ({ seq, name, text, startAt, endAt })) : []
  const resumed = turns.some((turn) => turn.startAt >= call.floorAt)
  return {
    state: call.capturing ? 'on' : 'off',
    reason: call.capturing ? null : call.off ? 'call' : gate.key === null ? 'disconnected' : 'site',
    call: call.id,
    epoch: call.epoch,
    floorAt: call.floorAt,
    nextSeq: (turns.at(-1)?.seq ?? 0) + 1,
    recent: resumed ? turns.slice(-RECENT) : [],
    gap: call.epoch > 1,
    turnCaptionsOn,
  }
}
