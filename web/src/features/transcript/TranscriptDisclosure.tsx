import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'

import { placeMarkers, type Marker } from './markers'
import { usePlayback, usePlaybackSelect } from './playback'
import { scrollWithin } from './scroll'
import { SegmentMarker, SegmentRow } from './SegmentRow'
import { findSegmentAt, speakerColorIndex, speakerName, type Transcript } from './segments'
import styles from './TranscriptView.module.css'
import { ConfirmDialog } from '../../app/ConfirmDialog'
import { useLeaveGuard } from '../../app/useLeaveGuard'
import { markersLabel } from '../../shared/format'

const NO_MARKERS: Marker[] = []

function Segments({
  transcript,
  markers,
  recordingId,
  anchorMs,
  onDirtyChange,
}: {
  transcript: Transcript
  markers: Marker[]
  recordingId: string
  anchorMs: number | null
  onDirtyChange: (dirty: boolean) => void
}) {
  const { t } = useTranslation('transcript')
  const { seek } = usePlayback()
  const listRef = useRef<HTMLDivElement>(null)
  const [follow, setFollow] = useState(true)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [splittingId, setSplittingId] = useState<string | null>(null)
  // Opening another segment while the correction has unsaved text waits for the answer here. `dirty` and
  // `editingId` are read through refs: a callback that changed with them would render every memoized row.
  const [dirty, setDirty] = useState(false)
  const [pendingId, setPendingId] = useState<string | null>(null)
  const dirtyRef = useRef(false)
  const editingRef = useRef<string | null>(null)
  useLayoutEffect(() => {
    editingRef.current = editingId
  }, [editingId])
  const setDirtyState = useCallback(
    (value: boolean) => {
      dirtyRef.current = value
      setDirty(value)
      onDirtyChange(value)
    },
    [onDirtyChange],
  )
  const requestEdit = useCallback((segmentId: string) => {
    if (dirtyRef.current && segmentId !== editingRef.current) setPendingId(segmentId)
    else setEditingId(segmentId)
  }, [])
  // A save in flight that lands while the dialog is open: nothing is lost any more, so the switch goes on.
  if (!dirty && pendingId !== null) {
    setEditingId(pendingId)
    setPendingId(null)
  }
  // A slow save of one segment never closes the editor the person opened meanwhile.
  const closeEdit = useCallback((segmentId: string) => {
    setEditingId((current) => (current === segmentId ? null : current))
  }, [])
  const { segments, speakers } = transcript
  // Only changing the active segment renders the list; a tick that does not change it never reaches here.
  const active = usePlaybackSelect((ms) => findSegmentAt(segments, ms))
  // The speaker's name and color and each segment's markers, computed once per transcript.
  const who = useMemo(
    () =>
      segments.map((segment) => ({
        name: speakerName(speakers.find((item) => item.id === segment.speaker_id)),
        color: speakerColorIndex(speakers, segment.speaker_id),
      })),
    [segments, speakers],
  )
  const markersAt = useMemo(() => {
    const byIndex = new Map<number, Marker[]>()
    placeMarkers(segments, markers).forEach((index, position) => {
      byIndex.set(index, [...(byIndex.get(index) ?? []), markers[position]])
    })
    return byIndex
  }, [segments, markers])

  const anchored = useRef(false)

  // Opened by the URL with `?t=` (search, chat source, marker): once, brings the list into the window and
  // centers the instant's segment in it.
  useEffect(() => {
    const list = listRef.current
    if (anchored.current || anchorMs === null || !list) return
    anchored.current = true
    const index = findSegmentAt(segments, anchorMs)
    if (index < 0) return
    list.scrollIntoView({ block: 'nearest' })
    scrollWithin(list, list.children[index], 'center')
  }, [anchorMs, segments])

  // Following the audio scrolls only the list, which is the container with its own scroll: `scrollIntoView` on the
  // segment would also scroll the page and take the player off screen.
  useEffect(() => {
    const list = listRef.current
    if (!follow || active < 0 || !list?.children[active]) return
    scrollWithin(list, list.children[active], 'nearest', 'smooth')
  }, [active, follow])

  return (
    <>
      <label className={`check ${styles.follow}`}>
        <input type="checkbox" checked={follow} onChange={(event) => setFollow(event.target.checked)} />
        <span className="box" />
        <span>{t('disclosure.follow')}</span>
      </label>
      {segments.length === 0 ? (
        <p className="text-muted">{t('disclosure.empty')}</p>
      ) : (
        <div ref={listRef} role="list" aria-label={t('disclosure.list')} className={styles.scroller}>
          {segments.map((segment, index) => (
            <SegmentRow
              key={segment.id}
              segment={segment}
              name={who[index].name}
              color={who[index].color}
              markers={markersAt.get(index) ?? NO_MARKERS}
              active={index === active}
              editing={editingId === segment.id}
              splitting={splittingId === segment.id}
              transcriptId={transcript.id}
              recordingId={recordingId}
              onSeek={seek}
              onEdit={requestEdit}
              onCloseEdit={closeEdit}
              onSplit={setSplittingId}
              onDirtyChange={setDirtyState}
            />
          ))}
        </div>
      )}
      {(markersAt.get(segments.length) ?? NO_MARKERS).map((marker) => (
        <SegmentMarker key={marker.id} marker={marker} recordingId={recordingId} />
      ))}
      {pendingId !== null && (
        <ConfirmDialog
          title={t('segment.discardTitle')}
          confirmLabel={t('editor.discard')}
          onCancel={() => setPendingId(null)}
          onConfirm={() => {
            setEditingId(pendingId)
            setPendingId(null)
          }}
        >
          <p>{t('segment.discardText')}</p>
        </ConfirmDialog>
      )}
    </>
  )
}

interface TranscriptDisclosureProps {
  transcript: Transcript
  markers: Marker[]
  recordingId: string
  /** The instant of the URL's `?t=`, for the one-time scroll to its segment. */
  anchorMs?: number | null
  open: boolean
  onOpenChange: (open: boolean) => void
}

/**
 * The collapsed transcript (`details.disclosure`): the summary states speakers, segments and markers; open,
 * it brings the segments with the markers, in an area with its own scroll. The speakers stay in their own block
 * (`SpeakersDisclosure`). The segments only render while it is open.
 */
export function TranscriptDisclosure({
  transcript,
  markers,
  recordingId,
  anchorMs = null,
  open,
  onOpenChange,
}: TranscriptDisclosureProps) {
  const { t } = useTranslation('transcript')
  // The correction being typed in an open segment; `Segments` unmounts on collapsing, so the flag lives here.
  const [dirty, setDirty] = useState(false)
  const [confirmCollapse, setConfirmCollapse] = useState(false)
  // A save in flight that lands while the collapse dialog is open: nothing is lost any more, so it collapses.
  useEffect(() => {
    if (!dirty && confirmCollapse) onOpenChange(false)
  }, [dirty, confirmCollapse, onOpenChange])
  const leaveDialog = useLeaveGuard(open && dirty, {
    title: t('segment.discardTitle'),
    message: <p>{t('segment.discardText')}</p>,
  })
  return (
    <details
      className={`disclosure ${styles.disclosure}`}
      open={open}
      onToggle={(event) => {
        if (event.currentTarget.open !== open) onOpenChange(event.currentTarget.open)
      }}
    >
      <summary
        onClick={(event) => {
          // Any click starts over: a collapse asked before and settled by a save must not come back.
          setConfirmCollapse(open && dirty)
          if (open && dirty) event.preventDefault()
        }}
      >
        {t('disclosure.title')}
        <span className="text-muted">
          {t('disclosure.speakers', { count: transcript.speakers.length })} ·{' '}
          {t('disclosure.segments', { count: transcript.segments.length })}
          {markers.length > 0 && (
            <>
              {' '}
              · <span className="marker-count">{markersLabel(markers.length)}</span>
            </>
          )}{' '}
          · {t('disclosure.openHint')}
        </span>
      </summary>
      {open && (
        <div className={styles.view}>
          <Segments transcript={transcript} markers={markers} recordingId={recordingId} anchorMs={anchorMs} onDirtyChange={setDirty} />
        </div>
      )}
      {confirmCollapse && dirty && (
        <ConfirmDialog
          title={t('segment.discardTitle')}
          confirmLabel={t('editor.discard')}
          onCancel={() => setConfirmCollapse(false)}
          onConfirm={() => {
            setConfirmCollapse(false)
            setDirty(false)
            onOpenChange(false)
          }}
        >
          <p>{t('segment.discardText')}</p>
        </ConfirmDialog>
      )}
      {leaveDialog}
    </details>
  )
}
