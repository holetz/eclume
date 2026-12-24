import { useTranslation } from 'react-i18next'
import type { Schemas } from '../../api/client'
import type { useMeeting } from './meeting'

/**
 * What the recording shows that came from the meeting: the title, and the names waiting for a decision.
 * Nothing at all for a recording with no meeting track.
 */
export function MeetingNotice({
  recording,
  meeting,
}: {
  recording: Schemas['Recording']
  meeting: ReturnType<typeof useMeeting>
}) {
  const { t } = useTranslation('transcript')
  const { data } = meeting
  if (data === undefined) {
    return meeting.isError ? <p role="status">{t('meeting.unreadable')}</p> : null
  }
  // Said only for the answer to this state of the recording, never for the one kept while it is read again.
  const titled =
    !meeting.isPlaceholderData &&
    data.title_from_meeting &&
    data.items.some((track) => track.title_applied && track.title === recording.title)
  const waiting = new Set(data.names.map((name) => name.speaker_id)).size
  if (!titled && waiting === 0) return null
  return (
    <p className="text-muted">
      {titled && <span>{t('meeting.title')} </span>}
      {waiting > 0 && <a href="#locutores">{t('meeting.names', { count: waiting })}</a>}
    </p>
  )
}
