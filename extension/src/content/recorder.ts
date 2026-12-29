import type { CallReply, Choice, OffReason, Report, Start } from '../core/calls.ts'
import type { Reading, Turn } from '../core/model.ts'
import { TurnTracker } from '../core/turns.ts'
import type { PageMessage } from '../background/messages.ts'
import type { Adapter } from '../sites/adapter.ts'

/** How the reading of the call on the page goes. Nothing of it is drawn there: the popup and the icon say it. */
export interface Badge {
  state: 'on' | 'off' | 'problem'
  reason: OffReason | null
  reading: Reading
  /** The call is over and only its end is missing: there is nothing to turn off any more. */
  over?: true
}

export interface RecorderOptions {
  doc: Document
  adapter: Adapter
  /** Rejects when the worker could not store the message: it is sent again. */
  send: (message: PageMessage) => Promise<CallReply>
  /** Told at each change of that. */
  show?: (badge: Badge | null) => void
  now?: () => number
}

/** The controls of a page vanish for a moment when it draws them again. */
const LEFT_MS = 5_000
/** After the person pressed the control that leaves, its absence is the end. The page may ask to confirm first. */
const PRESSED_MS = 15_000
/** The page's title changes a moment before or after the call itself. */
const TITLE_MS = 3_000
const ALIVE_MS = 10_000
const NO_NAMES_MS = 10_000
const NO_CAPTIONS_MS = 3 * 60_000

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
  /** When the page script saw this call begin: it tells one call from the next. */
  private joinedAt: number | null = null
  private starting = false
  private sending = false
  private failed = false
  /** A start of the call on the page got no answer: the worker may have the call all the same. */
  private unanswered = false
  private again = false
  private triedAt = 0
  private reported = ''
  private leftAt: number | null = null
  private pressedAt = -Infinity
  private pending = new Map<number, Turn>()
  /** The person's choice for the call on the page, until the worker has it. Only leaving the call drops it. */
  private choice: Choice | null = null
  /**
   * The last choice known for the call on the page, made here or anywhere, in case the worker loses it. Null
   * while the call was read without a break: "on" also says that something on the page was not read.
   */
  private known: Choice | null = null
  /** Grows each time a call is left: an answer about an earlier one never touches the next. */
  private visit = 0
  /** What a call left before the worker answered its start still has to hand over. */
  private late: { at: number; sure: boolean; turns: Turn[]; choice: Choice | null } | null = null
  /** Calls that ended here and whose end the worker has not stored yet. No other call starts before them. */
  private ends: PageMessage[] = []
  private ending = false
  private endTriedAt = 0
  private title: { value: string; since: number } | null = null
  private settled: string | null = null
  private reading: Reading = 'reading'
  private readingSince = { names: 0, captions: 0 }
  /** Captions on the page with words and no name, and when one last left it that way. */
  private nameless = new Map<object, string>()
  private namelessLeftAt: number | null = null
  private captionsSeen = false
  private lastSent = 0
  private refused: OffReason | null = null
  private observedOutside = false

  constructor(options: RecorderOptions) {
    this.o = { now: Date.now, show: () => undefined, ...options }
  }

  /** Looks at the page. Called at each change of it and at least once a second. */
  tick(): void {
    const { doc, adapter } = this.o
    const now = this.o.now()
    if (this.ends.length > 0 && now - this.endTriedAt >= 1_000) void this.deliverEnds()
    if (!adapter.inCall(doc)) {
      this.observedOutside = true
      if (!this.inside) return
      this.leftAt ??= now
      const sure = now - this.pressedAt <= PRESSED_MS || adapter.outside(doc)
      if (sure || now - this.leftAt >= LEFT_MS) this.leave(this.leftAt, sure)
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
      this.joinedAt = this.joined ? now : null
      this.observedOutside = false
    }
    if (!this.call) {
      const wait = this.refused !== null ? ALIVE_MS : this.failed ? 1_000 : 0
      if (!this.starting && this.ends.length === 0 && now - this.lastSent >= wait) void this.start()
      return
    }
    if (this.call.on) this.read(now)
    this.badge()
    const news = this.pending.size > 0 || this.reported !== this.summary() || now - this.lastSent >= ALIVE_MS
    if (this.failed ? now - this.triedAt >= 1_000 : news) void this.flush()
  }

  /** The person pressed something on the page. */
  press(target: Element): void {
    if (this.inside && this.o.adapter.leaves(target)) this.pressedAt = this.o.now()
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
    for (const message of this.ends) void this.o.send(message).catch(() => undefined)
  }

  /** The person's choice for this call, made at the page. */
  async turn(off: boolean): Promise<void> {
    if (!this.inside) return
    // From this moment nothing is read, and reading starts again only when the worker says so.
    this.choice = this.known = { off, at: this.o.now() }
    if (this.call) {
      this.call.on = false
      this.call.reason = 'call'
    }
    this.badge()
    await this.flush()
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
    // One person without a name is said too: what they say is not kept.
    const unnamed = entries.filter((e) => e.name.trim() === '' && e.text.trim() !== '')
    if (unnamed.length === 0) this.readingSince.names = now
    // Gone before it could be said above, and not just drawn again: its words are not kept either.
    for (const [node, text] of this.nameless) {
      if (!entries.some((e) => e.node === node || e.text.startsWith(text))) this.namelessLeftAt = now
    }
    this.nameless = new Map(unnamed.map((e) => [e.node, e.text]))
    if (!on || entries.length > 0) this.readingSince.captions = now
    this.captionsSeen ||= on
    this.reading = !on
      ? 'captions-off'
      : now - this.readingSince.names >= NO_NAMES_MS || (this.namelessLeftAt !== null && now - this.namelessLeftAt < NO_NAMES_MS)
        ? 'no-names'
        : now - this.readingSince.captions >= NO_CAPTIONS_MS
          ? 'no-captions'
          : 'reading'
    for (const turn of call.tracker.read(entries, now)) this.pending.set(turn.seq, turn)
  }

  /** Reading starts, or starts again: what was on the page before says nothing about now. */
  private forgetNames(now: number): void {
    this.readingSince = { names: now, captions: now }
    this.nameless = new Map()
    this.namelessLeftAt = null
  }

  private async start(): Promise<void> {
    this.starting = true
    this.lastSent = this.o.now()
    const { visit } = this
    try {
      const start = this.beginning()
      const reply = await this.o.send({ type: 'call/start', ...start })
      this.failed = false
      this.unanswered = false
      // Left while the worker was answering: the call exists there and has to end.
      if (visit !== this.visit) return this.endLate(reply)
      this.refused = reply.state === 'none' ? reply.reason : null
      if (reply.state === 'none' || reply.state === 'gone') {
        // What is on the page meanwhile is said while nothing is being read.
        this.joined = false
        this.pending.clear()
        return this.o.show(null)
      }
      if (this.choice === start.choice) this.choice = null
      const now = this.o.now()
      // Read before the worker lost the call: it goes on in the new one, after what is already there.
      const carried = carry([...this.pending.values()], reply.nextSeq)
      this.pending = new Map(carried.map((turn) => [turn.seq, turn]))
      const recent = reply.recent.length > 0 ? reply.recent : carried
      const tracker = new TurnTracker(reply.nextSeq + carried.length, reply.floorAt, recent, reply.gap)
      // Captions already on the page when reading starts in the middle of a call were not read by anyone.
      if (!this.joined && recent.length === 0) tracker.skip(this.o.adapter.captions(this.o.doc).entries, reply.floorAt)
      // Nor what was said between the person turning the call off and on again, before the worker had it.
      if (start.choice) tracker.skip(this.o.adapter.captions(this.o.doc).entries, now)
      const chosen = this.choice !== null
      this.call = { id: reply.call, epoch: reply.epoch, on: reply.state === 'on' && !chosen, reason: chosen ? 'call' : reply.reason, tracker }
      if (!chosen) this.learn(reply.reason, reply.gap)
      this.forgetNames(now)
      this.captionsSeen = false
      this.reported = this.summary()
      this.badge()
      if (reply.turnCaptionsOn) void this.turnCaptionsOn()
    } catch {
      this.failed = true
      if (visit === this.visit) this.unanswered = true
      else if (this.late) this.endUnanswered(this.late)
      this.badge()
    } finally {
      this.starting = false
      this.late = null
    }
    if (this.call) this.tick()
  }

  /** `broken`: reading started again after a time in which it was off, or what was read was deleted. */
  private learn(reason: OffReason | null, broken: boolean): void {
    const off = reason === 'call'
    if (this.known ? this.known.off !== off : off || broken) this.known = { off, at: this.o.now() }
  }

  private beginning(): Start {
    const said = [...this.pending.values()].map((turn) => turn.startAt)
    return { joined: this.joinedAt, choice: this.choice, since: said.length > 0 ? Math.min(...said) : null }
  }

  private endLate(reply: CallReply): void {
    const { late } = this
    if (!late || !('call' in reply)) return
    const report = { epoch: reply.epoch, turns: carry(late.turns, reply.nextSeq), title: null, reading: 'reading' as const, captionsSeen: false }
    this.ends.push({ type: 'call/end', call: reply.call, at: late.at, sure: late.sure, choice: late.choice, ...report })
    void this.deliverEnds()
  }

  /** A call this page left without knowing whether the worker has it. */
  private endUnanswered({ at, sure, choice }: { at: number; sure: boolean; choice: Choice | null }): void {
    this.ends.push({ type: 'call/left', at, sure, choice })
    void this.deliverEnds()
  }

  /** Sends what is new, one message at a time; what changes meanwhile goes in the next one. */
  private async flush(): Promise<void> {
    const call = this.call
    if (this.sending || !call) return
    this.sending = true
    const now = this.o.now()
    this.triedAt = now
    const batch = [...this.pending.values()]
    const summary = this.summary()
    this.again = false
    try {
      const { choice } = this
      if (choice !== null) {
        await this.o.send({ type: 'call/off', ...this.beginning(), choice })
        if (this.call !== call) return
        if (this.choice === choice) this.choice = null
      }
      const reply = await this.o.send(this.message(call, batch))
      this.failed = false
      this.lastSent = now
      this.reported = summary
      if (this.call !== call) return
      if (reply.state === 'gone' || reply.state === 'none') {
        // The worker no longer has it: the call on the page goes on as a new one, with what is pending and
        // with what the person chose for it. "On" goes too: only with it does the start leave out what is on
        // the page from the time it was off.
        this.choice ??= this.known
        this.call = null
        this.joined = false
        if (this.inside && !this.starting) void this.start()
        return
      }
      this.forget(batch)
      const wasOn = call.on && call.epoch === reply.epoch
      if ((reply.state === 'off' || !wasOn) && this.pending.size > 0) {
        // Read before the choice was known here: under the old epoch the worker keeps what came before it.
        await this.o.send(this.message(call, [...this.pending.values()]))
        this.pending.clear()
      }
      // Turned off on the page while this was on its way: the answer is older than that choice, which goes now.
      if (this.choice === null) {
        const paused = !call.on
        call.on = reply.state === 'on'
        call.reason = reply.reason
        this.learn(reply.reason, call.on && !wasOn)
        call.epoch = reply.epoch
        if (call.on && !wasOn) {
          this.title = null
          this.settled = null
          this.forgetNames(now)
          // Nothing was read since a press here, so all that is on the page was said before now.
          call.tracker.skip(this.o.adapter.captions(this.o.doc).entries, paused ? this.o.now() : reply.floorAt)
        }
        this.badge()
        if (reply.turnCaptionsOn) void this.turnCaptionsOn()
      }
    } catch {
      this.failed = true
    } finally {
      this.sending = false
    }
    this.badge()
    if (!this.failed && (this.again || this.choice !== null || this.pending.size > 0)) await this.flush()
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

  /**
   * Whatever belongs to the call goes with it: the next one inherits nothing. `sure` is false when its controls
   * only went away: it may go on in another window.
   */
  private leave(at: number, sure = true): void {
    const { call, choice } = this
    const turns = [...this.pending.values()]
    // The last words and the end go in one message, so neither arrives without the other.
    if (call) this.ends.push({ type: 'call/end', call: call.id, at, sure, choice, ...this.report(call, turns) })
    else if (this.starting) this.late ??= { at, sure, turns, choice }
    // The start on its way says by itself how it went.
    else if (this.unanswered) this.endUnanswered({ at, sure, choice })
    this.unanswered = false
    this.inside = false
    this.observedOutside = true
    this.visit += 1
    this.choice = this.known = null
    this.call = null
    if (call) this.refused = null
    this.pending = new Map()
    this.title = null
    this.settled = null
    this.leftAt = null
    this.pressedAt = -Infinity
    this.reading = 'reading'
    this.o.show(null)
    void this.deliverEnds()
  }

  /** Until the worker stores them, for as long as the page is there: they hold the last words of a call. */
  private async deliverEnds(): Promise<void> {
    if (this.ending || this.ends.length === 0) return
    this.ending = true
    this.endTriedAt = this.o.now()
    try {
      while (this.ends[0]) {
        await this.o.send(this.ends[0])
        this.ends.shift()
      }
      if (!this.call && !this.choice) this.o.show(null)
    } catch {
      this.waiting()
    } finally {
      this.ending = false
    }
  }

  /** An end that is not stored yet, on the page of the next call or of none. */
  private waiting(): void {
    if (this.choice) return this.badge()
    // A call reported as left holds nothing that was read: with none on the page there is nothing to say.
    if (!this.inside && !this.ends.some((end) => end.type === 'call/end')) return
    this.o.show({ state: 'problem', reason: null, reading: 'reading', ...(!this.inside && { over: true }) })
  }

  private badge(): void {
    const { call, choice, failed } = this
    if (!this.inside || (!call && !choice && !failed)) return
    if (call && !choice && !call.on && call.reason === 'site') return this.o.show(null)
    // Turned on again and not stored: it says so, and can be turned off again meanwhile.
    const off = choice ? choice.off || !failed : call !== null && !call.on
    const reading = call?.on ? this.reading : 'reading'
    const problem = failed || reading !== 'reading'
    this.o.show({ state: off ? 'off' : problem ? 'problem' : 'on', reason: choice ? 'call' : (call?.reason ?? null), reading })
  }
}

/** Turns the worker does not have yet, after the ones it has. */
function carry(turns: Turn[], nextSeq: number): Turn[] {
  return turns.map((turn, i) => ({ ...turn, seq: nextSeq + i }))
}
