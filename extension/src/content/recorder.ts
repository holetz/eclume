import type { CallReply, OffReason, Report } from '../core/calls.ts'
import type { Reading, Turn } from '../core/model.ts'
import { TurnTracker } from '../core/turns.ts'
import type { PageMessage } from '../background/messages.ts'
import type { Adapter } from '../sites/adapter.ts'

/** What the page shows about the extension while in a call. */
export interface Badge {
  state: 'on' | 'off' | 'problem'
  reason: OffReason | null
  reading: Reading
}

export interface RecorderOptions {
  doc: Document
  adapter: Adapter
  /** Rejects when the worker could not store the message: it is sent again. */
  send: (message: PageMessage) => Promise<CallReply>
  show: (badge: Badge | null) => void
  now?: () => number
}

/** The controls of a page vanish for a moment when it draws them again. */
const LEFT_MS = 5_000
/** The page's title changes a moment before or after the call itself. */
const TITLE_MS = 3_000
const ALIVE_MS = 10_000
const NO_NAMES_MS = 10_000
const NO_CAPTIONS_MS = 3 * 60_000
const BATCH = 200

interface ActiveCall {
  id: string
  epoch: number
  on: boolean
  reason: OffReason | null
  tracker: TurnTracker
}

/**
 * Follows the calls of one page for one adapter. It decides nothing: every message is answered with what
 * the worker wants, and while a call is off the captions and the title are not even looked at.
 */
export class Recorder {
  private readonly o: Required<RecorderOptions>
  private call: ActiveCall | null = null
  /** The page is in a call; the worker may still have said no. */
  private inside = false
  private joined = false
  private starting = false
  private sending = false
  private failed = false
  private again = false
  private triedAt = 0
  private reported = ''
  private leftAt: number | null = null
  private pending = new Map<number, Turn>()
  private title: { value: string; since: number } | null = null
  private settled: string | null = null
  private reading: Reading = 'reading'
  private readingSince = { names: 0, captions: 0 }
  private captionsSeen = false
  private lastSent = 0
  private refused: OffReason | null = null
  private observedOutside = false

  constructor(options: RecorderOptions) {
    this.o = { now: Date.now, ...options }
  }

  /** Looks at the page. Called at each change of it and at least once a second. */
  tick(): void {
    const { doc, adapter } = this.o
    const now = this.o.now()
    if (!adapter.inCall(doc)) {
      this.observedOutside = true
      if (!this.inside) return
      this.leftAt ??= now
      if (now - this.leftAt >= LEFT_MS) this.leave(this.leftAt)
      return
    }
    if (this.leftAt !== null) {
      const title = this.call?.on ? adapter.title(doc) : null
      if (title !== null && this.settled !== null && title !== this.settled) this.leave(this.leftAt)
      this.leftAt = null
    }
    if (!this.inside) {
      this.inside = true
      this.joined = this.observedOutside
      this.observedOutside = false
    }
    if (!this.call) {
      const wait = this.refused !== null ? ALIVE_MS : this.failed ? 1_000 : 0
      if (!this.starting && now - this.lastSent >= wait) void this.start()
      return
    }
    if (this.call.on) this.read(now)
    this.badge()
    const news = this.pending.size > 0 || this.reported !== this.summary() || now - this.lastSent >= ALIVE_MS
    if (this.failed ? now - this.triedAt >= 1_000 : news) void this.flush()
  }

  /** The worker asked for a report: a choice was made somewhere else. */
  nudge(): void {
    this.lastSent = 0
    this.again = true
    this.tick()
  }

  /** The page is closing: the browser delivers what is sent now, but waits for no answer. */
  close(): void {
    if (!this.inside) return
    if (this.call?.on && this.o.adapter.inCall(this.o.doc)) this.read(this.o.now())
    this.leave(this.leftAt ?? this.o.now())
  }

  /** The person's choice for this call, from the button on the page. */
  async turn(off: boolean): Promise<void> {
    if (this.call) this.call.on = false
    await this.o.send({ type: 'call/off', off }).catch(() => undefined)
    this.nudge()
  }

  async turnCaptionsOn(): Promise<void> {
    const call = this.call
    if (!call) return
    await this.o.adapter.turnCaptionsOn(this.o.doc, () => this.call === call && call.on && this.inside)
  }

  private read(now: number): void {
    const { doc, adapter } = this.o
    const call = this.call as ActiveCall
    const title = adapter.title(doc)
    if (title === null || title !== this.title?.value) this.title = title === null ? null : { value: title, since: now }
    else if (now - this.title.since >= TITLE_MS) this.settled = title

    const { on, entries } = adapter.captions(doc)
    const named = entries.length === 0 || entries.some((e) => e.name.trim() !== '')
    if (named) this.readingSince.names = now
    if (!on || entries.length > 0) this.readingSince.captions = now
    this.captionsSeen ||= on
    this.reading = !on
      ? 'captions-off'
      : now - this.readingSince.names >= NO_NAMES_MS
        ? 'no-names'
        : now - this.readingSince.captions >= NO_CAPTIONS_MS
          ? 'no-captions'
          : 'reading'
    for (const turn of call.tracker.read(entries, now)) this.pending.set(turn.seq, turn)
  }

  private async start(): Promise<void> {
    this.starting = true
    this.lastSent = this.o.now()
    const unsent = [...this.pending.values()].slice(0, BATCH)
    try {
      const reply = await this.o.send({ type: 'call/start', turns: unsent })
      this.failed = false
      this.refused = reply.state === 'none' ? reply.reason : null
      if (reply.state === 'none' || reply.state === 'gone') {
        // What is on the page meanwhile is said while nothing is being read.
        this.joined = false
        this.pending.clear()
        return this.o.show(null)
      }
      this.forget(unsent)
      const now = this.o.now()
      const tracker = new TurnTracker(reply.nextSeq, reply.floorAt, reply.recent, reply.gap)
      // Captions already on the page when reading starts in the middle of a call were not read by anyone.
      if (!this.joined && reply.recent.length === 0) tracker.skip(this.o.adapter.captions(this.o.doc).entries, reply.floorAt)
      this.call = { id: reply.call, epoch: reply.epoch, on: reply.state === 'on', reason: reply.reason, tracker }
      this.readingSince = { names: now, captions: now }
      this.captionsSeen = false
      this.reported = this.summary()
      this.badge()
      if (reply.turnCaptionsOn) void this.turnCaptionsOn()
    } catch {
      this.failed = true
      if (this.inside) this.o.show({ state: 'problem', reason: null, reading: 'reading' })
    } finally {
      this.starting = false
    }
    // Left while the worker was answering: the call exists there and has to end.
    if (!this.inside && this.call) this.finish(this.call, this.o.now())
    else if (this.call) this.tick()
  }

  /** Sends what is new, one message at a time; what changes meanwhile goes in the next one. */
  private async flush(): Promise<void> {
    const call = this.call
    if (this.sending || !call) return
    this.sending = true
    const now = this.o.now()
    this.triedAt = now
    const batch = [...this.pending.values()].slice(0, BATCH)
    const summary = this.summary()
    this.again = false
    try {
      const reply = await this.o.send(this.message(call, batch))
      this.failed = false
      this.lastSent = now
      this.reported = summary
      if (this.call !== call) return
      if (reply.state === 'gone' || reply.state === 'none') {
        // Another choice or a long sleep ended it there: the call on the page goes on as a new one, and
        // `start` takes what is still pending.
        this.call = null
        this.joined = false
        if (this.inside && !this.starting) void this.start()
        return
      }
      this.forget(batch)
      const wasOn = call.on && call.epoch === reply.epoch
      if ((reply.state === 'off' || !wasOn) && this.pending.size > 0) {
        // Read before the choice was known here: under the old epoch the worker keeps what came before it.
        const rest = [...this.pending.values()]
        await this.o.send(this.message(call, rest.slice(0, BATCH)))
        this.pending.clear()
      }
      call.on = reply.state === 'on'
      call.reason = reply.reason
      call.epoch = reply.epoch
      if (call.on && !wasOn) {
        this.title = null
        this.settled = null
        this.readingSince = { names: now, captions: now }
        call.tracker.skip(this.o.adapter.captions(this.o.doc).entries, reply.floorAt)
      }
      this.badge()
      if (reply.turnCaptionsOn) void this.turnCaptionsOn()
    } catch {
      this.failed = true
    } finally {
      this.sending = false
    }
    this.badge()
    if (!this.failed && (this.again || this.pending.size > 0)) void this.flush()
  }

  /** What the worker knows besides the turns: a change of it is told at once. */
  private summary(): string {
    return JSON.stringify([this.settled, this.reading, this.captionsSeen])
  }

  private message(call: ActiveCall, turns: Turn[]): PageMessage {
    return { type: 'call/report', call: call.id, ...this.report(call, turns) }
  }

  private report(call: ActiveCall, turns: Turn[]): Report {
    return { epoch: call.epoch, turns, title: call.on ? this.settled : null, reading: this.reading, captionsSeen: this.captionsSeen }
  }

  private forget(sent: Turn[]): void {
    // A turn that grew while it was being sent stays.
    for (const turn of sent) if (this.pending.get(turn.seq) === turn) this.pending.delete(turn.seq)
  }

  private leave(at: number): void {
    const call = this.call
    this.inside = false
    this.observedOutside = true
    if (call) this.finish(call, at)
  }

  /** The last words and the end go in one message, so neither arrives without the other. */
  private finish(call: ActiveCall, at: number): void {
    const turns = [...this.pending.values()]
    const messages: PageMessage[] = []
    while (turns.length > BATCH) messages.push(this.message(call, turns.splice(0, BATCH)))
    messages.push({ type: 'call/end', call: call.id, at, ...this.report(call, turns) })
    this.call = null
    this.refused = null
    this.pending = new Map()
    this.title = null
    this.settled = null
    this.leftAt = null
    this.reading = 'reading'
    this.o.show(null)
    // Sent at once, without waiting between them: the page may be closing.
    for (const message of messages) void this.insist(message)
  }

  private async insist(message: PageMessage): Promise<void> {
    for (let attempt = 0; attempt < 5; attempt += 1) {
      try {
        await this.o.send(message)
        return
      } catch {
        await new Promise((resolve) => setTimeout(resolve, 1_000 * 2 ** attempt))
      }
    }
  }

  private badge(): void {
    const call = this.call
    if (!call) return
    if (call.reason === 'site' && !call.on) return this.o.show(null)
    const problem = this.failed || (call.on && this.reading !== 'reading')
    this.o.show({ state: call.on ? (problem ? 'problem' : 'on') : 'off', reason: call.reason, reading: this.reading })
  }
}
