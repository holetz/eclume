// The draft of the hand-edited summary survives reloading the tab: it stays in `sessionStorage` per
// recording, with the version it was written on, and beside it, in a second key, a mark with the recording and the
// summary it was typed for (#736). A draft that does not carry a matching mark is never offered as if it belonged to
// this summary: before #733 a draft of one recording could be stored under another, and nothing in the draft itself
// tells that apart. Reading and writing never break the screen (pattern of `app/storage.ts`); with no storage, the
// draft only lasts while the edit is open.

export interface SummaryDraft {
  base_version: number
  content_md: string
}

interface DraftMark {
  recording_id: string
  summary_id: string | null
}

/** The summary version the editor opens on: the draft is checked against it. */
export interface OpenSummary {
  id: string
  version: number
}

export interface StoredSummaryDraft {
  /** The draft that belongs to this recording and summary, or `null`. */
  draft: SummaryDraft | null
  /** The summary the draft was typed on top of. */
  summary_id: string | null
  /** There was a draft in storage and it was not offered: it has no mark or the mark is not this summary's. */
  unmatched: boolean
}

const key = (recordingId: string) => `eclume-resumo-rascunho:${recordingId}`
// The same prefix, so the account switch sweeps both.
const markKey = (recordingId: string) => `${key(recordingId)}:origem`

function parse<T>(raw: string | null): Partial<T> | null {
  if (!raw) return null
  try {
    const value: unknown = JSON.parse(raw)
    return typeof value === 'object' && value !== null ? (value as Partial<T>) : null
  } catch {
    return null
  }
}

/** Reads the draft; pure, the storage is cleaned when the draft is written or deleted. */
export function readSummaryDraft(recordingId: string, opened?: OpenSummary | null): StoredSummaryDraft {
  const none: StoredSummaryDraft = { draft: null, summary_id: null, unmatched: false }
  try {
    const stored = window.sessionStorage.getItem(key(recordingId))
    if (!stored) return none
    const draft = parse<SummaryDraft>(stored)
    if (!draft || typeof draft.base_version !== 'number' || typeof draft.content_md !== 'string') return none
    const mark = parse<DraftMark>(window.sessionStorage.getItem(markKey(recordingId)))
    const unmatched: StoredSummaryDraft = { draft: null, summary_id: null, unmatched: true }
    if (!mark || mark.recording_id !== recordingId) return unmatched
    const summaryId = typeof mark.summary_id === 'string' ? mark.summary_id : null
    // The same version number must be the same summary; an older base is the conflict path, shown with its notice.
    if (opened && draft.base_version === opened.version && summaryId !== opened.id) return unmatched
    return { draft: { base_version: draft.base_version, content_md: draft.content_md }, summary_id: summaryId, unmatched: false }
  } catch {
    return none
  }
}

/** Saves the draft with its mark; `null` deletes both. */
export function writeSummaryDraft(recordingId: string, draft: SummaryDraft | null, summaryId: string | null = null): void {
  try {
    if (draft === null) {
      window.sessionStorage.removeItem(key(recordingId))
      window.sessionStorage.removeItem(markKey(recordingId))
    } else {
      window.sessionStorage.setItem(markKey(recordingId), JSON.stringify({ recording_id: recordingId, summary_id: summaryId }))
      window.sessionStorage.setItem(key(recordingId), JSON.stringify(draft))
    }
  } catch {
    // With no storage, the draft does not survive the reload.
  }
}
