import type { Tx } from './db.ts'
import type { Call, Reading, Turn } from './model.ts'
import { cutNames } from './names.ts'
import { LIMITS, PART_BYTES, pack } from './pack.ts'
import { deleteTrack } from './outbox.ts'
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
  platform: string
  tabId: number
  documentId: string
}

export type OffReason = 'call' | 'site' | 'disconnected'

/** What the page script is told after each message. */
export type CallReply =
  | { state: 'none'; reason: OffReason }
  /** The worker knows no such call: ask again. */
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

/** What the person chose for a call, and when it was pressed. */
export interface Choice {
  off: boolean
  at: number
}

export interface Start {
  /** The moment the page script saw the call begin, or null when it was already going on. */
  joined: number | null
  /** Pressed on the page before the worker had the call. */
  choice: Choice | null
  /** When the first caption was said that the page read and could not hand over, or null. */
  since: number | null
}

export interface Report {
  epoch: number
  turns: Turn[]
  title: string | null
  reading: Reading
  captionsSeen: boolean
}

const RECENT = 50
/** What was read is sent when the page says nothing for this long, with its tab still there. */
export const SILENT_MS = 5 * 60_000

export async function callOf(tx: Tx, page: Pick<Page, 'documentId'>): Promise<Call | undefined> {
  return (await tx.all('calls')).find((c) => c.documentId === page.documentId)
}

/**
 * The page is in a call. A call still open for the page that began at another moment (`joined`) is another
 * one, whose end never arrived. Without that moment, another copy of the script takes over the same call.
 */
export async function startCall(tx: Tx, page: Page, gate: Gate, { joined, choice, since }: Start, now: number): Promise<CallReply> {
  for (const other of await tx.all('calls')) {
    const another = other.documentId === page.documentId ? joined !== null && other.joined !== joined : other.tabId === page.tabId
    if (another) await closeCall(tx, other, other.seenAt)
  }
  const open = await callOf(tx, page)
  if (open) return reply(tx, await settle(tx, choose(wake(open, page, now), choice, now), gate, now), gate, true)
  if (gate.key === null) return { state: 'none', reason: 'disconnected' }
  if (!gate.open) return { state: 'none', reason: 'site' }
  const call: Call = choose({
    ...page,
    joined,
    id: crypto.randomUUID(),
    key: gate.key,
    title: null,
    startedAt: Math.min(since ?? now, now),
    seenAt: now,
    aliveAt: now,
    off: false,
    chosenAt: 0,
    capturing: true,
    pausedAt: 0,
    epoch: 1,
    floorAt: now,
    captionsHandled: false,
    reading: 'reading',
    asleep: false,
  }, choice, now)
  return reply(tx, await settle(tx, call, gate, now), gate, true)
}

/** The last press wins, whatever the order the choices arrive in. A clock that was set back decides nothing. */
function choose(call: Call, choice: Choice | null, now: number): Call {
  if (!choice || (choice.at < call.chosenAt && call.chosenAt <= now)) return call
  return { ...call, off: choice.off, chosenAt: choice.at }
}

/** The page spoke again: the same call, with the same choices, starts a new track from here. */
function wake(call: Call, page: Page, now: number): Call {
  const awake = { ...call, tabId: page.tabId, aliveAt: now }
  return call.asleep ? { ...awake, asleep: false, startedAt: now, seenAt: now } : awake
}

/** Brings a call in line with what the person and the browser decided, and stores it. */
export async function settle(tx: Tx, call: Call, gate: Gate, now: number): Promise<Call> {
  const capturing = !call.off && gate.open && gate.key !== null
  let next = call
  if (gate.key !== null && gate.key !== call.key) {
    // Another server or account: what was read stays for the old one, and the call goes on for the new.
    await toTracks(tx, call, now)
    next = { ...call, key: gate.key, title: null, startedAt: now, seenAt: now, capturing, pausedAt: now, epoch: call.epoch + 1, floorAt: now }
  } else if (capturing !== call.capturing) {
    next = capturing ? { ...call, capturing, epoch: call.epoch + 1, floorAt: now, seenAt: now } : { ...call, capturing, pausedAt: stoppedAt(call, now), seenAt: now }
  }
  tx.put('calls', next)
  return next
}

/** Reading stopped at the press, which the worker may learn about much later. */
function stoppedAt(call: Call, now: number): number {
  return call.off ? Math.min(Math.max(call.chosenAt, call.startedAt), now) : now
}

/** What the page read since its last message. An empty report is only a sign of life. */
export async function report(tx: Tx, id: string, page: Page, gate: Gate, sent: Report, now: number): Promise<CallReply> {
  const open = await callOf(tx, page)
  if (open?.id !== id) return { state: 'gone' }
  const found = wake(open, page, now)
  // A report that crossed with the person's choice keeps only what was said before it.
  const kept = sent.turns.filter((turn) => (turn.endAt <= found.pausedAt && turn.startAt >= open.startedAt) || (found.capturing && sent.epoch === found.epoch))
  for (const turn of kept) {
    // The page may have read it while the worker could not save, after the last track was closed.
    found.startedAt = Math.min(found.startedAt, Math.max(turn.startAt, found.floorAt))
    tx.put('turns', { ...turn, call: id })
  }
  const call = { ...(await settle(tx, found, gate, now)) }
  if (call.capturing && sent.epoch === call.epoch) {
    call.seenAt = now
    call.reading = sent.reading
    call.title = sent.title === null ? call.title : clip(sent.title, LIMITS.title)
    call.captionsHandled ||= sent.captionsSeen
  }
  tx.put('calls', call)
  return reply(tx, call, gate, false)
}

/** The page left the call at `at`, with what it read last and a choice it had not handed over. */
export async function endCall(tx: Tx, id: string, page: Page, gate: Gate, sent: Report, at: number, choice: Choice | null, now: number): Promise<void> {
  const open = await callOf(tx, page)
  // Also an end already stored whose answer was lost, or a call the person deleted: it is never made again,
  // or deleted words could come back. If the row was lost, so are the last words.
  if (open?.id !== id) return
  // Left while it said nothing: what was read is already in its track, and there was nothing after it.
  if (open.asleep && sent.turns.length === 0) return tx.delete('calls', id)
  // Turned on again and never read since: the call ends where reading stopped.
  if (choice?.off) await turnCall(tx, open, choice, gate, now)
  await report(tx, id, page, gate, sent, now)
  const call = (await callOf(tx, page)) as Call
  await closeCall(tx, call, Math.min(Math.max(at, call.startedAt), now))
}

/** The page left a call it has no id for. With no call here nothing happens: none is ever made. */
export async function leaveCall(tx: Tx, page: Page, gate: Gate, at: number, choice: Choice | null, now: number): Promise<void> {
  const open = await callOf(tx, page)
  if (!open) return
  if (choice) await turnCall(tx, open, choice, gate, now)
  const call = (await callOf(tx, page)) as Call
  await closeCall(tx, call, Math.min(Math.max(at, call.startedAt), now))
}

export async function turnCall(tx: Tx, call: Call, choice: Choice, gate: Gate, now: number): Promise<void> {
  await settle(tx, choose(call, choice, now), gate, now)
}

/**
 * Deletes everything read of a call: what is open, which goes on from here if it is still on, and the tracks
 * it already became, at the server too. False when nothing of it is kept here any more.
 */
export async function eraseCall(tx: Tx, id: string, now: number): Promise<boolean> {
  const call = await tx.get('calls', id)
  if (call) {
    tx.deleteOf('turns', id)
    tx.put('calls', { ...call, title: null, startedAt: now, seenAt: now, floorAt: now, pausedAt: now, epoch: call.epoch + 1 })
  }
  const rest = [...(await tx.all('tracks')), ...(await tx.all('outcomes'))].filter((row) => row.call === id)
  for (const row of rest) await deleteTrack(tx, row.id)
  return call !== undefined || rest.length > 0
}

/** Ends a call. Its choices end with it. */
export async function closeCall(tx: Tx, call: Call, endedAt: number): Promise<void> {
  tx.delete('calls', call.id)
  await toTracks(tx, call, endedAt)
}

/** Turns what was read of a call into tracks to send. `endedAt` counts only while it was being read. */
async function toTracks(tx: Tx, call: Call, endedAt: number): Promise<void> {
  if (call.asleep) return
  const turns = await tx.of('turns', call.id)
  tx.deleteOf('turns', call.id)
  if (turns.length === 0) {
    // Turned off before anything was said: there is nothing the person would want sent.
    if (!call.capturing) return
    if (call.title === null) {
      return void tx.put('outcomes', { id: crypto.randomUUID(), call: call.id, uuid: null, key: call.key, platform: call.platform, title: null, endedAt, result: 'nothing-read' })
    }
  }
  for (const packed of pack({ startedAt: call.startedAt, endedAt: call.capturing ? endedAt : Math.min(call.pausedAt, endedAt) }, cutNames(turns))) {
    const id = crypto.randomUUID()
    packed.parts.forEach((part, i) => tx.put('parts', { track: id, number: i + 1, turns: part }))
    tx.put('tracks', {
      id,
      call: call.id,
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

/**
 * Ends the calls whose tab is gone, at the last moment each was read. A page that only went silent may come
 * back in the same call: what was read is sent, and what the person chose for the call stays.
 */
export async function reap(tx: Tx, tabs: Set<number>, now: number): Promise<void> {
  for (const call of await tx.all('calls')) {
    if (!tabs.has(call.tabId)) await closeCall(tx, call, call.seenAt)
    else if (!call.asleep && now - call.aliveAt > SILENT_MS) {
      await toTracks(tx, call, call.seenAt)
      tx.put('calls', { ...call, asleep: true, title: null, startedAt: call.seenAt, floorAt: call.seenAt })
    }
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
