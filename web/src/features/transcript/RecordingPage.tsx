import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router'
import { errorMessage } from '../../api/problem'
import { isOnShow } from '../../app/lateWrites'
import { refusalOf } from '../../app/polling'
import { steadyPress } from '../../app/steadyPress'
import { useHelpTopic } from '../../app/help'
import { usePageTitle } from '../../app/usePageTitle'
import { ChatPanel } from './ChatPanel'
import { FieldsPanel } from './FieldsPanel'
import { MarkerBar } from './MarkerBar'
import { useMeeting } from './meeting'
import { MeetingNotice } from './MeetingNotice'
import { useMarkers } from './markers'
import { Pipeline } from './Pipeline'
import { PlaybackProvider } from './PlaybackProvider'
import { AudioDeletedNotice } from './RetryTranscription'
import { Player } from './Player'
import { useRecording, useRefreshOnPipeline, useTranscript } from './queries'
import { RecordingHeader } from './RecordingHeader'
import styles from './RecordingPage.module.css'
import { parseStart } from './segments'
import { useSummaryState } from './summary'
import { SpeakersDisclosure } from './SpeakersDisclosure'
import { SplitRecording } from './SplitRecording'
import { ChangeTypeDialog, SummaryDoc } from './SummaryDoc'
import { TranscriptDisclosure } from './TranscriptDisclosure'

/** The library URL the person came from (calendar, list or search); without it, the library. */
function useBackTo(): string {
  const { state } = useLocation()
  const from = (state as { from?: unknown } | null)?.from
  return typeof from === 'string' && from.startsWith('/') ? from : '/'
}

/**
 * Keyed by the recording: going straight from one recording to another on this route (a notification, a link) keeps
 * the page mounted, and what is open on the first (a field form, the summary editor, a segment correction, its
 * transcript) must not follow to the second, where Save would write the first one's text onto it (#725).
 */
export function RecordingPage() {
  const { id = '' } = useParams()
  return <RecordingPageOf key={id} />
}

function RecordingPageOf() {
  useHelpTopic('gravacao')
  const { t } = useTranslation('transcript')
  const { id = '' } = useParams()
  const [params] = useSearchParams()
  const navigate = useNavigate()
  const backTo = useBackTo()
  const startMs = parseStart(params.get('t'))
  const recording = useRecording(id)
  const transcript = useTranscript(recording.data?.transcript_id ?? null)
  // A 4xx stays on screen until a read succeeds: a later 5xx never brings back what it took away.
  const refusal = refusalOf(recording)
  const transcriptRefusal = refusalOf(transcript)
  // With `?t=` (coming from search), the transcript opens already at the segment.
  const [transcriptOpen, setTranscriptOpen] = useState(startMs !== null)
  const [speakersOpen, setSpeakersOpen] = useState(false)
  const [changingType, setChangingType] = useState(false)
  const summary = useSummaryState(id, Boolean(recording.data?.transcript_id))
  const markers = useMarkers(id, (recording.data?.marker_count ?? 0) > 0)
  useRefreshOnPipeline(recording.data)
  const meeting = useMeeting(id, [recording.data?.title, recording.data?.updated_at, transcript.data?.revision])
  // Stopped waiting for the names (`speakers` step in `waiting`), the Locutores block opens by itself, and the
  // link in the "Aguardando locutores" notice (`#locutores`) reopens it if the person has collapsed it.
  const awaitingSpeakers =
    recording.data?.pipeline.some((step) => step.step === 'speakers' && step.state === 'waiting') ?? false
  // Adjusted during render (not in an effect): on entering the wait, the block opens once.
  const [wasAwaiting, setWasAwaiting] = useState(false)
  if (awaitingSpeakers !== wasAwaiting) {
    setWasAwaiting(awaitingSpeakers)
    if (awaitingSpeakers) setSpeakersOpen(true)
  }
  useEffect(() => {
    const onHash = () => {
      if (window.location.hash === '#locutores') setSpeakersOpen(true)
    }
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])
  usePageTitle(recording.data?.title ?? t('page.title'))

  const back = (
    <Link to={backTo} className={styles.back}>
      {t('page.back')}
    </Link>
  )

  // A transient failure (network or 5xx) keeps the screen as it is: the content loaded, else the status; the read
  // goes on by itself. Only a client error (4xx) replaces it with the error, and it stays until a read succeeds.
  if (refusal !== null) {
    return (
      <div className={styles.content}>
        {back}
        <p className="alert alert-error" role="alert">
          {errorMessage(refusal)}
        </p>
      </div>
    )
  }

  const data = recording.data
  if (data === undefined) {
    // A first load that failed says so and keeps the way back, while it goes on reading.
    if (recording.errorUpdateCount === 0) return <p role="status">{t('page.loading')}</p>
    return (
      <div className={styles.content}>
        {back}
        <p role="status">{t('page.loadFailed')}</p>
      </div>
    )
  }
  return (
    // The audio notice, the markers and the transcript come in above the summary after it is on screen.
    <div className={`bleed ${styles.layout}`} onMouseDown={steadyPress}>
      <div className={styles.content}>
        {back}
        <RecordingHeader
          recording={data}
          hasSummary={Boolean(summary.data?.current)}
          onDeleted={() => {
            // The id of the route this page is keyed by, never the one in the answer.
            if (isOnShow(`/gravacoes/${id}`)) navigate(backTo, { state: { notice: t('page.deleted') } })
          }}
        />
        <MeetingNotice recording={data} meeting={meeting} />
        <Pipeline recording={data} />

        <PlaybackProvider
          recordingId={data.id}
          durationMs={data.duration_ms}
          startMs={startMs}
          audioDeleted={Boolean(data.audio_deleted_at)}
          listening={Boolean(data.listening_audio)}
        >
          {/* Inside the playback: the dialog offers the player's current position as a cut point. Keyed by the
              recording, so the dialog closes when the split opens the first new recording. */}
          <div className={styles.tools}>
            <SplitRecording
              key={data.id}
              recording={data}
              markers={markers.data ?? []}
              secondCallMs={meeting.data?.items.find((track) => track.split_at_ms !== null)?.split_at_ms ?? null}
            />
          </div>
          {data.transcript_id !== null && (
            <>
              {/* Fixed below the header: pausing is one click away from anywhere on the page. */}
              <div className={styles.playerDock}>
                {data.audio_deleted_at ? <AudioDeletedNotice /> : <Player markers={markers.data ?? []} />}
              </div>
              <MarkerBar markers={markers.data ?? []} />
            </>
          )}
          {data.transcript_id === null ? (
            <p className={styles.pending}>
              {data.status === 'failed'
                ? t('page.noTranscriptFailed')
                : t('page.transcriptPending')}
            </p>
          ) : transcriptRefusal !== null ? (
            <p className="alert alert-error" role="alert">
              {errorMessage(transcriptRefusal)}
            </p>
          ) : transcript.data === undefined ? (
            // Under a transient failure the loaded transcript stays (an open correction with it); only a first load
            // that failed says so.
            <p role="status">
              {transcript.errorUpdateCount === 0 ? t('page.loadingTranscript') : t('page.loadTranscriptFailed')}
            </p>
          ) : (
            <>
              <SpeakersDisclosure transcript={transcript.data} open={speakersOpen} onOpenChange={setSpeakersOpen} />
              <TranscriptDisclosure
                transcript={transcript.data}
                markers={markers.data ?? []}
                recordingId={data.id}
                anchorMs={startMs}
                open={transcriptOpen}
                onOpenChange={setTranscriptOpen}
              />
            </>
          )}
        </PlaybackProvider>

        {data.transcript_id !== null && (
          <div className={styles.docGrid}>
            <SummaryDoc
              recording={data}
              transcriptRevision={transcript.data?.revision}
              onChangeType={() => setChangingType(true)}
            />
            <FieldsPanel recording={data} onChangeType={() => setChangingType(true)} />
          </div>
        )}
        {changingType && <ChangeTypeDialog recording={data} onClose={() => setChangingType(false)} />}
      </div>
      <ChatPanel
        recordingId={data.id}
        hasTranscript={data.transcript_id !== null}
        hasSummary={Boolean(summary.data?.current)}
        agendaTypeId={data.agenda_type?.id ?? null}
        className={styles.chat}
      />
    </div>
  )
}
