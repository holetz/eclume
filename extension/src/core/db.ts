import type { Followed } from './follow.ts'
import type { Call, Connection, Outcome, Part, SiteSettings, Track, Turn } from './model.ts'

// Everything the extension keeps, in the IndexedDB of its own origin. A page or a content script runs in
// the origin of the site and has no way to open it; `chrome.storage` is open to content scripts.
export interface Schema {
  settings: { connection: Connection; sites: Record<string, SiteSettings>; followed: Followed[] }
  calls: Call
  turns: Turn & { call: string }
  tracks: Track
  parts: Part
  outcomes: Outcome
}

const KEYS = {
  calls: 'id',
  turns: ['call', 'seq'],
  tracks: 'id',
  parts: ['track', 'number'],
  outcomes: 'id',
} as const
type Table = keyof typeof KEYS
type Key = string | number | (string | number)[]

function done<T>(request: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result)
    request.onerror = () => reject(request.error ?? new Error('IndexedDB request failed'))
  })
}

/** One transaction over every table: a step of the extension happens whole or not at all. */
export class Tx {
  private readonly tx: IDBTransaction

  constructor(tx: IDBTransaction) {
    this.tx = tx
  }

  get<T extends Table>(table: T, key: Key): Promise<Schema[T] | undefined> {
    return done(this.tx.objectStore(table).get(key))
  }

  all<T extends Table>(table: T): Promise<Schema[T][]> {
    return done(this.tx.objectStore(table).getAll())
  }

  /** The rows of a table whose key starts with `owner`, in key order. */
  of<T extends 'turns' | 'parts'>(table: T, owner: string): Promise<Schema[T][]> {
    return done(this.tx.objectStore(table).getAll(IDBKeyRange.bound([owner], [owner, []])))
  }

  put<T extends Table>(table: T, row: Schema[T]): void {
    this.tx.objectStore(table).put(row)
  }

  delete(table: Table, key: Key): void {
    this.tx.objectStore(table).delete(key)
  }

  deleteOf(table: 'turns' | 'parts', owner: string): void {
    this.tx.objectStore(table).delete(IDBKeyRange.bound([owner], [owner, []]))
  }

  setting<K extends keyof Schema['settings']>(key: K): Promise<Schema['settings'][K] | undefined> {
    return done(this.tx.objectStore('settings').get(key))
  }

  set<K extends keyof Schema['settings']>(key: K, value: Schema['settings'][K] | null): void {
    const store = this.tx.objectStore('settings')
    if (value === null) store.delete(key)
    else store.put(value, key)
  }
}

export class Database {
  private readonly name: string
  private opened: Promise<IDBDatabase> | null = null

  constructor(name = 'eclume') {
    this.name = name
  }

  private open(): Promise<IDBDatabase> {
    this.opened ??= new Promise<IDBDatabase>((resolve, reject) => {
      const request = indexedDB.open(this.name, 1)
      request.onupgradeneeded = () => {
        request.result.createObjectStore('settings')
        for (const [table, keyPath] of Object.entries(KEYS)) {
          request.result.createObjectStore(table, { keyPath: keyPath as string | string[] })
        }
      }
      request.onsuccess = () => {
        // The browser may close it (disk trouble): the next use opens it again.
        request.result.onclose = () => (this.opened = null)
        resolve(request.result)
      }
      request.onerror = () => reject(request.error ?? new Error('IndexedDB did not open'))
    }).catch((error: unknown) => {
      this.opened = null
      throw error
    })
    return this.opened
  }

  /** Runs `work` in one transaction and resolves after it is on disk. `work` awaits only the `Tx`. */
  async run<T>(mode: 'readonly' | 'readwrite', work: (tx: Tx) => Promise<T>): Promise<T> {
    const db = await this.open()
    const tx = db.transaction(['settings', ...Object.keys(KEYS)], mode, { durability: 'strict' })
    const finished = new Promise<void>((resolve, reject) => {
      tx.oncomplete = () => resolve()
      tx.onabort = () => reject(tx.error ?? new Error('IndexedDB transaction aborted'))
    })
    try {
      const result = await work(new Tx(tx))
      await finished
      return result
    } catch (error) {
      finished.catch(() => undefined)
      try {
        tx.abort()
      } catch {
        // It was already over.
      }
      throw error
    }
  }

  async close(): Promise<void> {
    const db = await this.opened?.catch(() => null)
    db?.close()
    this.opened = null
  }
}
