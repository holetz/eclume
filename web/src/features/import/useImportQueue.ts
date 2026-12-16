// The import queue: several files, each with the recording start read from the metadata and confirmed
// by the person, converted and uploaded one at a time. The converted audio stays in memory while the
// page is open, to resume the upload that failed.
import { useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useRef, useState } from 'react'
import { errorMessage } from '../../api/problem'
import { guardChunkReload } from '../../app/chunkReload'
import { i18n } from '../../i18n'
import type { MediaProbe } from '../../lib/media-convert'
import type { UploadProgress } from '../../upload/multipart'

type ItemState =
  | { kind: 'reading' }
  | { kind: 'ready' }
  | { kind: 'converting'; ratio: number }
  | { kind: 'uploading'; progress: UploadProgress | null }
  | { kind: 'done'; recordingId: string; deduplicated: boolean }
  | { kind: 'error'; message: string; resumable: boolean }
  | { kind: 'canceled' }

export interface ImportDate {
  /** Value of `<input type=datetime-local>`, in local time: `YYYY-MM-DDTHH:MM`. */
  value: string
  /**
   * `metadata` (read from the file), `metadata_day` (only the day in the file, the time from the modification),
   * `file_date` (modification date) or `user` (edited).
   */
  source: 'metadata' | 'metadata_day' | 'file_date' | 'user'
  detail: string
}

export interface ImportItem {
  id: string
  file: File
  probe: MediaProbe | null
  date: ImportDate
  /** Transcription language of this file (or `auto`); without it, the account's applies. */
  language?: string
  state: ItemState
}

export interface ImportQueue {
  items: ImportItem[]
  /** A file is converting or uploading. */
  sending: boolean
  add: (files: Iterable<File>) => void
  setDate: (id: string, value: string) => void
  /** Changes a file in the queue (the language, in the modal). */
  edit: (id: string, change: (item: ImportItem) => ImportItem) => void
  remove: (id: string) => void
  send: () => void
  cancel: (id: string) => void
  retry: (id: string) => void
  /** Removes from the queue what has already finished (uploaded or canceled). */
  clearFinished: () => void
}

interface Runtime {
  converted?: { blob: Blob; sha256: string; durationSec: number }
  uploadId?: string
  /** From the upload code the run already loaded: an upload id exists only after it. */
  cancelUpload?: (uploadId: string) => Promise<void>
  controller?: AbortController
  canceled?: boolean
}

/** File name without the extension, for the Opus name. */
function fileStem(name: string): string {
  const dot = name.lastIndexOf('.')
  return (dot > 0 ? name.slice(0, dot) : name).trim() || 'gravação'
}

/** `YYYY-MM-DDTHH:MM` in local time, the `datetime-local` format. */
export function toLocalInput(date: Date): string {
  const pad = (value: number) => String(value).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`
}

/** The source the upload sends: from the metadata without editing, or confirmed by the person. */
export function recordedAtSource(date: ImportDate): 'file_metadata' | 'user' {
  return date.source === 'metadata' || date.source === 'metadata_day' ? 'file_metadata' : 'user'
}

// The conversion and the upload load on demand (they are not on the first screen). Their error classes are
// recognized by name, so the queue does not import the modules just to run `instanceof`.
function isEngineError(error: unknown, name: 'MediaConvertError' | 'UploadError'): error is Error & { code: string } {
  return error instanceof Error && error.name === name
}

// What the browsers say when a dynamically imported module does not load: Chromium ("Failed to fetch dynamically
// imported module"), Firefox ("error loading dynamically imported module") and Safari ("Importing a module script
// failed"). The conversion wraps the failure of its own chunks (`cause`), so the chain is walked.
const CHUNK_FAILURE = /dynamically imported module|importing a module script failed/i

function isChunkFailure(error: unknown): boolean {
  let current = error
  for (let depth = 0; depth < 5; depth++) {
    // The ffmpeg worker rejects with a string, which the conversion stores as `cause`.
    if (typeof current === 'string') return CHUNK_FAILURE.test(current)
    if (!(current instanceof Error)) return false
    if (CHUNK_FAILURE.test(current.message)) return true
    current = current.cause
  }
  return false
}

function describe(error: unknown): string {
  // Not the connection message: a chunk that is missing (an old tab after a deploy) is not a dropped network, and a
  // browser may remember the failed import, so a retry is not promised; the files wait for the person's choice.
  // `engine-load`: ffmpeg.load() failed, whatever its text (the core fetches its own wasm, with no `import()` wording).
  const engineLoad = isEngineError(error, 'MediaConvertError') && error.code === 'engine-load'
  if (engineLoad || isChunkFailure(error)) return i18n.t('import:status.chunkFailed')
  if (isEngineError(error, 'MediaConvertError') || isEngineError(error, 'UploadError')) return error.message
  return errorMessage(error)
}

// The conversion and the upload load on demand. A chunk that fails to load (here or inside the conversion, which loads
// WebCodecs, ffmpeg and Mediabunny itself) rejects to the queue, which keeps the files and shows the item's retryable
// error (`describe` says to reconnect and try again, and to reload and add the files again only if that fails); the page is not reloaded over them
// (`guardChunkReload` in `useImportQueue`). Nothing is requested at idle: a failed `import()` may be remembered by the
// browser for the page's lifetime (not verified here), so only a use the person asked for can hit it, and the message
// only suggests a retry before the reload (it may fail again); reloading, which the leave warning confirms while files are unsent, is the person's choice.
const loadConvert = () => import('../../lib/media-convert')
const loadUpload = () => import('../../upload/multipart')

/** Files still to send: neither finished nor canceled. A reload or leaving the page would drop them. */
export function hasUnsent(items: ImportItem[]): boolean {
  return items.some((item) => item.state.kind !== 'done' && item.state.kind !== 'canceled')
}

const BUSY: ItemState['kind'][] = ['converting', 'uploading']
let nextId = 0

export function useImportQueue(): ImportQueue {
  const queryClient = useQueryClient()
  const [items, setItems] = useState<ImportItem[]>([])
  const itemsRef = useRef(items)
  const runtime = useRef(new Map<string, Runtime>())
  const running = useRef(false)
  // Ids the person confirmed: by Send (the files ready at that moment) or by retrying the file. The upload loop takes
  // only these, so a file added later, or left ready, waits for its own confirmation of date and language.
  const confirmed = useRef(new Set<string>())

  // The queue lives in the ref, the source of truth of the upload loop (which does not wait for React to render); the
  // state only mirrors the ref for the screen.
  const commit = useCallback((next: ImportItem[]) => {
    itemsRef.current = next
    setItems(next)
  }, [])
  const update = useCallback(
    (id: string, change: (item: ImportItem) => ImportItem) =>
      commit(itemsRef.current.map((item) => (item.id === id ? change(item) : item))),
    [commit],
  )
  const setState = useCallback((id: string, state: ItemState) => update(id, (item) => ({ ...item, state })), [update])

  // A failed chunk never reloads the page while files are unsent, whichever chunk it was.
  useEffect(() => guardChunkReload(() => hasUnsent(itemsRef.current)), [])

  // Counts the unmounts of this queue. A drain that began before one stops for good (the files left in the queue are
  // never taken): the shell is mounted again for another account, and what this one had not sent must not go out as it.
  // StrictMode's simulated unmount happens before any drain exists, so it costs nothing.
  const generation = useRef(0)
  useEffect(() => {
    const map = runtime.current
    return () => {
      generation.current += 1
      map.forEach((entry) => entry.controller?.abort())
    }
  }, [])

  const add = useCallback(
    (files: Iterable<File>) => {
      const added = [...files].map<ImportItem>((file) => ({
        id: `arquivo-${++nextId}`,
        file,
        probe: null,
        date: { value: toLocalInput(new Date(file.lastModified)), source: 'file_date', detail: 'lastModified' },
        state: { kind: 'reading' },
      }))
      commit([...itemsRef.current, ...added])
      for (const item of added) {
        runtime.current.set(item.id, {})
        const reading = loadConvert().then(async ({ probeMedia, readRecordedAt }) => {
          const probe = probeMedia(item.file).catch(() => null)
          return Promise.all([probe, readRecordedAt(item.file)])
        })
        // The code that did not load leaves the date from the modification and no probe: the file stays in the queue.
        void reading.catch(() => [null, null] as const).then(([probed, read]) =>
          update(item.id, (current) => ({
            ...current,
            probe: probed,
            // A date already edited by the person is not replaced by the reading.
            date:
              current.date.source === 'user' || !read
                ? current.date
                : {
                    value: toLocalInput(read.at),
                    source: read.precision === 'day' ? 'metadata_day' : read.source,
                    detail: read.detail,
                  },
            state: current.state.kind === 'reading' ? { kind: 'ready' } : current.state,
          })),
        )
      }
    },
    [commit, update],
  )

  const setDate = useCallback(
    (id: string, value: string) => update(id, (item) => ({ ...item, date: { ...item.date, value, source: 'user' } })),
    [update],
  )

  const remove = useCallback(
    (id: string) => {
      const item = itemsRef.current.find((candidate) => candidate.id === id)
      if (!item || BUSY.includes(item.state.kind)) return
      runtime.current.delete(id)
      confirmed.current.delete(id)
      commit(itemsRef.current.filter((candidate) => candidate.id !== id))
    },
    [commit],
  )

  /** Converts (if not yet) and uploads a file; returns when it finishes, fails or is canceled. */
  const process = useCallback(
    async (id: string) => {
      const entry = runtime.current.get(id) ?? {}
      runtime.current.set(id, entry)
      entry.canceled = false
      const controller = new AbortController()
      entry.controller = controller
      const item = itemsRef.current.find((candidate) => candidate.id === id)
      if (!item) return
      // This run's own entry says it was canceled (`cancel` deletes it from the map, so a new try gets a fresh one):
      // whatever an engine or the upload delivers late - progress, result or error - never touches the item again.
      const report = (state: ItemState) => {
        if (!entry.canceled) setState(id, state)
      }
      try {
        // Busy from the start, while the engine loads: Remove is refused and Cancel aborts this run.
        report(entry.converted ? { kind: 'uploading', progress: null } : { kind: 'converting', ratio: 0 })
        const [{ convertAudio, OUTPUT_FORMAT }, { runUpload, cancelUpload }] = await Promise.all([
          loadConvert(),
          loadUpload(),
        ])
        if (entry.canceled || controller.signal.aborted) return
        entry.cancelUpload = cancelUpload
        if (!entry.converted) {
          entry.converted = await convertAudio(item.file, {
            signal: controller.signal,
            onProgress: ({ ratio }) => report({ kind: 'converting', ratio }),
          })
        }
        if (entry.canceled || controller.signal.aborted) return
        report({ kind: 'uploading', progress: null })
        const audio = entry.converted
        const outcome = await runUpload(
          {
            blob: audio.blob,
            sha256: audio.sha256,
            filename: `${fileStem(item.file.name)}${OUTPUT_FORMAT.extension}`,
            contentType: OUTPUT_FORMAT.mimeType,
            durationMs: audio.durationSec * 1000,
            recordedAt: new Date(item.date.value).toISOString(),
            recordedAtSource: recordedAtSource(item.date),
            language: item.language,
          },
          {
            uploadId: entry.uploadId,
            signal: controller.signal,
            onCreated: (uploadId) => {
              entry.uploadId = uploadId
            },
            onProgress: (progress) => report({ kind: 'uploading', progress }),
          },
        )
        if (entry.canceled) return
        runtime.current.delete(id)
        report({ kind: 'done', ...outcome })
        void queryClient.invalidateQueries({ queryKey: ['recordings'] })
      } catch (error) {
        if (entry.canceled) return
        // Upload expired or aborted on the server: the next attempt starts another one.
        if (isEngineError(error, 'UploadError') && error.code === 'upload_gone') entry.uploadId = undefined
        report({ kind: 'error', message: describe(error), resumable: Boolean(entry.uploadId) })
      } finally {
        entry.controller = undefined
      }
    },
    [queryClient, setState],
  )

  /** Processes the ready files, one at a time, until the queue empties. */
  const drain = useCallback(async () => {
    if (running.current) return
    running.current = true
    const mine = generation.current
    try {
      for (;;) {
        if (generation.current !== mine) break
        const next = itemsRef.current.find(
          (item) => item.state.kind === 'ready' && item.date.value && confirmed.current.has(item.id),
        )
        if (!next) break
        confirmed.current.delete(next.id)
        await process(next.id)
      }
    } finally {
      running.current = false
    }
  }, [process])

  const send = useCallback(() => {
    for (const item of itemsRef.current) {
      if (item.state.kind === 'ready' && item.date.value) confirmed.current.add(item.id)
    }
    void drain()
  }, [drain])

  const cancel = useCallback(
    (id: string) => {
      const entry = runtime.current.get(id)
      if (entry) {
        entry.canceled = true
        entry.controller?.abort(new DOMException('Import cancelled.', 'AbortError'))
        const uploadId = entry.uploadId
        if (uploadId) void entry.cancelUpload?.(uploadId).catch(() => {})
        runtime.current.delete(id)
      }
      confirmed.current.delete(id)
      setState(id, { kind: 'canceled' })
    },
    [setState],
  )

  const retry = useCallback(
    (id: string) => {
      confirmed.current.add(id)
      setState(id, { kind: 'ready' })
      void drain()
    },
    [drain, setState],
  )

  const clearFinished = useCallback(
    () => commit(itemsRef.current.filter((item) => item.state.kind !== 'done' && item.state.kind !== 'canceled')),
    [commit],
  )

  const sending = items.some((item) => BUSY.includes(item.state.kind))
  return { items, sending, add, setDate, edit: update, remove, send, cancel, retry, clearFinished }
}
