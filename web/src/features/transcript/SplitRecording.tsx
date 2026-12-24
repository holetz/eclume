import { useEffect, useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router'
import type { Schemas } from '../../api/client'
import { errorMessage } from '../../api/problem'
import { ConfirmDialog } from '../../app/ConfirmDialog'
import { hms, type Marker } from './markers'
import { usePlayback } from './playback'
import { cutPoints, isOpen, partDurations, useRequestSplit, useSplit, withinLimits } from './split'

type Recording = Schemas['Recording']

const REASONS = ['audio_cut_failed', 'recording_changed', 'recording_gone', 'storage_failed'] as const
type Reason = (typeof REASONS)[number]

function isReason(code: string): code is Reason {
  return (REASONS as readonly string[]).includes(code)
}

/**
 * Split… on the recording page: the cut at a marker or at the player's position, both parts' durations,
 * the option to discard the part after the cut and the 30 s limit; the split runs in the background and,
 * when it ends, the page moves to the first new recording (the original no longer exists).
 */
export function SplitRecording({
  recording,
  markers,
  secondCallMs = null,
}: {
  recording: Recording
  markers: readonly Marker[]
  /** Where the meeting tracks say a second call begins: offered, never cut without the confirmation. */
  secondCallMs?: number | null
}) {
  const { t } = useTranslation('transcript')
  const id = useId()
  const navigate = useNavigate()
  const { clock } = usePlayback()
  const [open, setOpen] = useState(false)
  const [points, setPoints] = useState<ReturnType<typeof cutPoints>>([])
  const [atMs, setAtMs] = useState(0)
  const [discardAfter, setDiscardAfter] = useState(false)
  const [splitId, setSplitId] = useState<string | null>(null)
  const request = useRequestSplit(recording.id)
  const split = useSplit(splitId)
  const firstPart = split.data?.state === 'done' ? split.data.recording_ids[0] : undefined

  useEffect(() => {
    if (firstPart) void navigate(`/gravacoes/${firstPart}`, { replace: true })
  }, [firstPart, navigate])

  const durationMs = recording.duration_ms
  if (
    (recording.status !== 'transcribed' && recording.status !== 'failed') ||
    recording.audio_deleted_at ||
    durationMs === null
  )
    return null

  const openDialog = (preferred: number | null) => {
    const offered = cutPoints(markers, clock.get(), preferred)
    setPoints(offered)
    setAtMs(preferred ?? (offered.find((point) => withinLimits(point.atMs, durationMs)) ?? offered[0]).atMs)
    setDiscardAfter(false)
    setSplitId(null)
    request.reset()
    setOpen(true)
  }
  const [first, second] = partDurations(atMs, durationMs)
  const allowed = withinLimits(atMs, durationMs)
  const running = request.isPending || isOpen(split.data) || split.data?.state === 'done'
  const failed = split.data?.state === 'failed' ? split.data : null

  return (
    <>
      <button type="button" className="btn btn-secondary" onClick={() => openDialog(null)}>
        {t('split.action')}
      </button>
      {secondCallMs !== null && (
        <p className="alert">
          {t('split.secondCall', { time: hms(secondCallMs) })}{' '}
          <button type="button" className="btn btn-secondary btn-sm" onClick={() => openDialog(secondCallMs)}>
            {t('split.there')}
          </button>
        </p>
      )}
      {open && (
        <ConfirmDialog
          title={t('split.title')}
          confirmLabel={discardAfter ? t('split.discardConfirm') : t('split.confirm')}
          busy={running || !allowed}
          onCancel={() => setOpen(false)}
          onConfirm={() =>
            request.mutate(
              { at_ms: atMs, discard_after: discardAfter },
              { onSuccess: (created) => setSplitId(created.id) },
            )
          }
        >
          <div className="field">
            <label htmlFor={id}>{t('split.point')}</label>
            <select
              id={id}
              className="input"
              value={atMs}
              onChange={(event) => setAtMs(Number(event.target.value))}
              disabled={running}
            >
              {points.map((point) => (
                <option key={point.marker?.id ?? (point.meeting ? 'meeting' : 'current')} value={point.atMs}>
                  {point.meeting
                    ? t('split.meetingPoint', { time: hms(point.atMs) })
                    : point.marker === null
                    ? t('split.current', { time: hms(point.atMs) })
                    : point.marker.note
                      ? t('split.markerNote', {
                          time: hms(point.atMs),
                          note: point.marker.note,
                        })
                      : t('split.marker', { time: hms(point.atMs) })}
                </option>
              ))}
            </select>
          </div>
          <p role="status">
            {discardAfter
              ? t('split.kept', { first: hms(first), second: hms(second) })
              : t('split.parts', { first: hms(first), second: hms(second) })}
          </p>
          {!allowed && (
            <p className="alert alert-warning" role="alert">
              {t('split.tooShort')}
            </p>
          )}
          <label className="check">
            <input
              type="checkbox"
              checked={discardAfter}
              onChange={(event) => setDiscardAfter(event.target.checked)}
              disabled={running}
            />
            <span className="box" />
            <span>{t('split.discard')}</span>
          </label>
          <span className="field-hint">{t('split.discardHint')}</span>
          <p>{t('split.text')}</p>
          {running && <p role="status">{t('split.running')}</p>}
          {request.isError && (
            <p className="alert alert-error" role="alert">
              {errorMessage(request.error)}
            </p>
          )}
          {split.isError && (
            <p className="alert alert-error" role="alert">
              {errorMessage(split.error)}
            </p>
          )}
          {failed && (
            <p className="alert alert-error" role="alert">
              {t('split.failed', {
                reason:
                  failed.error && isReason(failed.error.code)
                    ? t(`split.reason.${failed.error.code}`)
                    : (failed.error?.message ?? ''),
              })}
            </p>
          )}
        </ConfirmDialog>
      )}
    </>
  )
}
