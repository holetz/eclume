// What the person has in hand in each Agent conversation: the typed text, the skill picked, what is on its way and what
// failed. It belongs to the conversation, not to the mounted page (holetz/eclume#749): the page shows the entry of the
// conversation on screen, and a request writes to the entry it started in, whatever is mounted when it ends.
import { useQueryClient, type QueryClient } from '@tanstack/react-query'
import { useSyncExternalStore } from 'react'
import { onAccountEpochEnd } from '../../api/client'
import { guardChunkReload } from '../../app/chunkReload'

/** The key of the new-conversation screen: the conversation that has no id yet, also while it is being created. */
export const NEW = ''

/** Told when it is shown, so it follows the locale. */
type Message = () => string

export interface Work {
  text: string
  skill: string
  /** The conversation is being created: only ever true of `NEW`. */
  creating: boolean
  /** A question is on its way, its conversation's creation included. */
  sending: boolean
  /** Files are on their way, their conversation's creation included. */
  uploading: boolean
  sendError: Message | null
  uploadError: Message | null
}

const NOTHING: Work = {
  text: '',
  skill: '',
  creating: false,
  sending: false,
  uploading: false,
  sendError: null,
  uploadError: null,
}

class AgentWork {
  private ended = false
  private readonly entries = new Map<string, Work>()
  private readonly listeners = new Set<() => void>()
  // The app's own reload after a failed chunk would drop what is in hand, also with the person on another page.
  private readonly unguard = guardChunkReload(() =>
    [...this.entries.values()].some((work) => work.text || work.creating || work.sending || work.uploading),
  )
  // Emptied as the session ends, with nobody opening the Agent again: the text is the user's own data.
  private readonly unfollow = onAccountEpochEnd(() => {
    this.ended = true
    this.entries.clear()
    this.unguard()
    this.unfollow()
  })

  /** Whether the session it belongs to is still the one in use: past it, a request that ends does nothing more. */
  live = () => !this.ended

  has = (key: string) => this.entries.has(key)

  get = (key: string): Work => this.entries.get(key) ?? NOTHING

  set(key: string, change: Partial<Work>): void {
    if (this.ended) return
    this.entries.set(key, { ...this.get(key), ...change })
    this.publish()
  }

  /** The conversation was deleted. */
  drop(key: string): void {
    this.entries.delete(key)
    this.publish()
  }

  /**
   * The conversation being created has its id: everything in hand goes to it. `open` changes the route in between, so
   * the box is never empty on the way.
   */
  created(id: string, open: () => void): void {
    this.set(id, { ...this.get(NEW), creating: false })
    open()
    this.drop(NEW)
  }

  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => {
      this.listeners.delete(listener)
    }
  }

  private publish() {
    for (const listener of this.listeners) listener()
  }
}

// One per tab (its query client) and per session: the next session starts with nothing of the last one.
const works = new WeakMap<QueryClient, AgentWork>()

export function workOf(client: QueryClient): AgentWork {
  let work = works.get(client)
  if (!work?.live()) {
    work = new AgentWork()
    works.set(client, work)
  }
  return work
}

/** The entry of the conversation on screen, followed as it changes, and the store for the requests to write to. */
export function useAgentWork(key: string): [Work, AgentWork] {
  const work = workOf(useQueryClient())
  return [useSyncExternalStore(work.subscribe, () => work.get(key)), work]
}
