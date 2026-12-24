import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { Trans, useTranslation } from 'react-i18next'
import { Link } from 'react-router'
import { api } from '../../api/client'
import { errorMessage, unwrap } from '../../api/problem'

import { PEOPLE_KEY } from '../people/queries'
import { PersonCombobox } from '../people/PersonCombobox'
import { meetingKey, useDecideName, useMeeting, type MeetingName } from './meeting'
import { transcriptKey, updateTranscriptCache } from './queries'
import { pickSample } from './speakerSample'
import { usePlayback, usePlaybackSelect } from './playback'
import { speakerColorIndex, speakerName, type Speaker, type Transcript } from './segments'
import styles from './SpeakersPanel.module.css'
import { formatDuration } from '../../shared/format'

export function SpeakersPanel({ transcript }: { transcript: Transcript }) {
  const { t } = useTranslation('transcript')
  const [merging, setMerging] = useState(false)
  const [notice, setNotice] = useState('')
  const titleId = useId()
  const { speakers } = transcript
  const meeting = useMeeting(transcript.recording_id, [transcript.revision])

  return (
    <section id="locutores" tabIndex={-1} className={styles.panel} aria-labelledby={titleId}>
      <h6 id={titleId} className="visually-hidden">
        {t('speakers.title')}
      </h6>
      <ul className={styles.list}>
        {speakers.map((speaker) => (
          <SpeakerItem
            key={speaker.id}
            transcriptId={transcript.id}
            recordingId={transcript.recording_id}
            meetingNames={meeting.data?.names.filter((name) => name.speaker_id === speaker.id) ?? []}
            speaker={speaker}
            segments={transcript.segments}
            color={speakerColorIndex(speakers, speaker.id)}
          />
        ))}
      </ul>
      {meeting.isError && <p role="status">{t('meeting.unreadable')}</p>}
      <p className="visually-hidden" role="status">
        {notice}
      </p>
      {speakers.length > 1 &&
        (merging ? (
          <MergeForm
            transcript={transcript}
            onDone={(message) => {
              setMerging(false)
              setNotice(message)
            }}
          />
        ) : (
          <button type="button" className="btn btn-secondary btn-sm" onClick={() => setMerging(true)}>
            {t('speakers.merge')}
          </button>
        ))}
    </section>
  )
}

function SpeakerSample({ segments, speakerId, name }: { segments: Transcript['segments']; speakerId: string; name: string }) {
  const { t } = useTranslation('transcript')
  const { clock, seek, toggle, playing, onSeek, error } = usePlayback()
  const sample = pickSample(segments, speakerId)
  const startMs = sample?.startMs ?? 0
  const endMs = sample?.endMs ?? 0
  // The person asked for this sample: normal playback crossing its window is not a request.
  const [requested, setRequested] = useState(false)
  const inside = usePlaybackSelect((ms) => ms >= startMs && ms < endMs)
  const sounding = Boolean(sample) && requested && playing && inside

  // A pause, or a seek made by anyone else, ends the request.
  // A stop the provider makes after an audio failure is not a pause: the request survives it and Retry.
  const failed = useRef(false)
  useEffect(() => {
    failed.current = error !== null
  }, [error])
  const wasPlaying = useRef(false)
  useEffect(() => {
    if (playing) {
      wasPlaying.current = true
    } else if (wasPlaying.current && !failed.current) {
      wasPlaying.current = false
      setRequested(false)
    }
  }, [playing])
  // Read by the clock's listener, which runs before the render that would drop the subscription.
  const live = useRef(false)
  useEffect(
    () =>
      onSeek(() => {
        live.current = false
        setRequested(false)
      }),
    [onSeek],
  )

  useEffect(() => {
    if (!sounding) return
    live.current = true
    // Stop by itself at the sample's end.
    return clock.subscribe(() => {
      if (live.current && clock.get() >= endMs) {
        live.current = false
        setRequested(false)
        toggle()
      }
    })
  }, [sounding, clock, toggle, endMs])

  function play() {
    seek(startMs, true)
    // After the seek, which ends any earlier request, this one's own.
    setRequested(true)
  }

  if (!sample) return null
  return (
    <button
      type="button"
      className="btn btn-ghost btn-sm"
      aria-pressed={sounding}
      aria-label={t(sounding ? 'speakers.stopSampleLabel' : 'speakers.playSampleLabel', { name })}
      onClick={() => (sounding ? toggle() : play())}
    >
      {t(sounding ? 'speakers.stopSample' : 'speakers.playSample')}
    </button>
  )
}

function SpeakerItem({
  transcriptId,
  recordingId,
  meetingNames,
  speaker,
  segments,
  color,
}: {
  transcriptId: string
  recordingId: string
  meetingNames: MeetingName[]
  speaker: Speaker
  segments: Transcript['segments']
  color: number
}) {
  const { t } = useTranslation(['transcript', 'common'])
  const queryClient = useQueryClient()
  const [editing, setEditing] = useState(false)
  const [linking, setLinking] = useState(false)
  const [label, setLabel] = useState(speaker.label)
  const inputId = useId()
  const patch = (body: { label?: string; person_id?: string | null }) =>
    unwrap(
      api.PATCH('/api/v1/transcripts/{transcript_id}/speakers/{speaker_id}', {
        params: { path: { transcript_id: transcriptId, speaker_id: speaker.id } },
        body,
      }),
    )
  const apply = (updated: Speaker) =>
    updateTranscriptCache(queryClient, transcriptId, (transcript) => ({
      ...transcript,
      speakers: transcript.speakers.map((s) => (s.id === updated.id ? updated : s)),
    }))
  // A speaker named or unnamed changes what the meeting still suggests: read it again.
  const readMeeting = () => queryClient.invalidateQueries({ queryKey: meetingKey(recordingId) })
  const rename = useMutation({
    mutationFn: (newLabel: string) => patch({ label: newLabel }),
    onSuccess: (updated) => {
      apply(updated)
      readMeeting()
      setEditing(false)
    },
  })
  // Linking or unlinking changes counts, segments and voiceprints in the people directory.
  const link = useMutation({
    mutationFn: (personId: string | null) => patch({ person_id: personId }),
    onSuccess: (updated) => {
      apply(updated)
      readMeeting()
      queryClient.invalidateQueries({ queryKey: PEOPLE_KEY })
      setLinking(false)
    },
  })
  const reject = useMutation({
    mutationFn: (personId: string) =>
      unwrap(
        api.DELETE('/api/v1/transcripts/{transcript_id}/speakers/{speaker_id}/suggestions/{person_id}', {
          params: { path: { transcript_id: transcriptId, speaker_id: speaker.id, person_id: personId } },
        }),
      ),
    onSuccess: apply,
  })

  const decide = useDecideName(recordingId, transcriptId)

  function submit(event: FormEvent) {
    event.preventDefault()
    const value = label.trim()
    if (value) rename.mutate(value)
  }

  const name = speakerName(speaker)
  const suggestions = speaker.person ? [] : (speaker.suggestions ?? [])
  // A speaker somebody named has nothing left to suggest, whatever an earlier read said.
  const fromMeeting = speaker.person ? [] : meetingNames
  const idle = !editing && !linking
  const deciding = link.isPending || reject.isPending || decide.isPending

  return (
    <li className={styles.item} data-speaker={color}>
      <div className={styles.row}>
        <span className={styles.dot} aria-hidden="true" />
        <div className={styles.info}>
          <span className={styles.name}>{name}</span>
          <span className={styles.detail}>
            {speaker.person ? (
              <Trans
                t={t}
                i18nKey="speakers.person"
                values={{ name: speaker.person.name }}
                components={{ person: <Link to={`/pessoas/${speaker.person.id}`} /> }}
              />
            ) : (
              t('speakers.noPerson')
            )}
          </span>
          {speaker.talk_ms != null && (
            <span className={styles.detail}>{t('speakers.talk', { duration: formatDuration(speaker.talk_ms) })}</span>
          )}
        </div>
      </div>
      {idle && speaker.person && speaker.auto_score != null && (
        <div className={styles.suggestion}>
          <span>
            {t(speaker.from_meeting ? 'speakers.fromMeeting' : 'speakers.auto', {
              percent: Math.round(speaker.auto_score * 100),
            })}
          </span>
          <span className={styles.buttons}>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => link.mutate(speaker.person!.id)}
              disabled={deciding}
              aria-label={t('speakers.confirmLabel', { person: speaker.person.name, name })}
            >
              {t('speakers.confirm')}
            </button>
          </span>
        </div>
      )}
      {idle && suggestions.length > 0 && (
        <ul className={styles.suggestions} aria-label={t('speakers.suggestions', { name })}>
          {suggestions.map((suggestion) => (
            <li key={suggestion.person.id} className={styles.suggestion}>
              <span>
                <Trans
                  t={t}
                  i18nKey="speakers.looksLike"
                  values={{ name: suggestion.person.name, percent: Math.round(suggestion.score * 100) }}
                  components={{ person: <strong /> }}
                />
              </span>
              <span className={styles.buttons}>
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={() => link.mutate(suggestion.person.id)}
                  disabled={deciding}
                  aria-label={t('speakers.acceptLabel', { person: suggestion.person.name, name })}
                >
                  {t('speakers.accept')}
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  onClick={() => reject.mutate(suggestion.person.id)}
                  disabled={deciding}
                  aria-label={t('speakers.rejectLabel', { person: suggestion.person.name, name })}
                >
                  {t('speakers.reject')}
                </button>
              </span>
            </li>
          ))}
        </ul>
      )}
      {idle && fromMeeting.length > 0 && (
        <ul className={styles.suggestions} aria-label={t('speakers.meetingSuggestions', { name })}>
          {fromMeeting.map((suggestion) => (
            <li key={suggestion.name} className={styles.suggestion}>
              <span>
                <Trans
                  t={t}
                  i18nKey="speakers.meetingName"
                  values={{ name: suggestion.name }}
                  components={{ person: <strong /> }}
                />
              </span>
              <span className={styles.buttons}>
                {suggestion.people.length === 0 ? (
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    onClick={() => decide.mutate({ name: suggestion, accept: true })}
                    disabled={deciding}
                    aria-label={t('speakers.useNameLabel', { suggested: suggestion.name, name })}
                  >
                    {t('speakers.useName')}
                  </button>
                ) : (
                  suggestion.people.map((person) => (
                    <button
                      key={person.id}
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() => decide.mutate({ name: suggestion, accept: true, personId: person.id })}
                      disabled={deciding}
                      aria-label={t('speakers.acceptLabel', { person: person.name, name })}
                    >
                      {t('speakers.linkPerson', { person: person.name })}
                    </button>
                  ))
                )}
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  onClick={() => decide.mutate({ name: suggestion, accept: false })}
                  disabled={deciding}
                  aria-label={t('speakers.refuseNameLabel', { suggested: suggestion.name, name })}
                >
                  {t('speakers.refuse')}
                </button>
              </span>
            </li>
          ))}
          <li className="field-hint">{t('speakers.refuseHint')}</li>
        </ul>
      )}
      {decide.isError && (
        <p className="alert alert-error" role="alert">
          {errorMessage(decide.error)}
        </p>
      )}
      {idle && (
        <div className={styles.buttons}>
          <SpeakerSample segments={segments} speakerId={speaker.id} name={name} />
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => {
              setLabel(speaker.label)
              rename.reset()
              setEditing(true)
            }}
            aria-label={t('speakers.renameLabel', { name })}
          >
            {t('speakers.rename')}
          </button>
          {speaker.person ? (
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={() => link.mutate(null)}
              disabled={link.isPending}
              aria-label={t('speakers.unlinkLabel', { name, person: speaker.person.name })}
            >
              {t('speakers.unlink')}
            </button>
          ) : (
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={() => {
                link.reset()
                setLinking(true)
              }}
              aria-label={t('speakers.linkLabel', { name })}
            >
              {t('speakers.link')}
            </button>
          )}
        </div>
      )}
      {linking && (
        <PersonCombobox
          label={t('speakers.personFor', { name })}
          onSelect={(person) => link.mutate(person.id)}
          onCancel={() => setLinking(false)}
        />
      )}
      {(link.isError || reject.isError) && (
        <p className="alert alert-error" role="alert">
          {errorMessage(link.error ?? reject.error)}
        </p>
      )}
      {editing && (
        <form className={styles.form} onSubmit={submit}>
          <label htmlFor={inputId} className="visually-hidden">
            {t('speakers.newName', { name })}
          </label>
          <input
            id={inputId}
            className="input"
            value={label}
            onChange={(event) => setLabel(event.target.value)}
            onKeyDown={(event) => event.key === 'Escape' && setEditing(false)}
            autoFocus
          />
          <div className={styles.actions}>
            <button type="submit" className="btn btn-primary btn-sm" disabled={rename.isPending || !label.trim()}>
              {t('common:save')}
            </button>
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => setEditing(false)}>
              {t('common:cancel')}
            </button>
          </div>
          {rename.isError && (
            <p className="alert alert-error" role="alert">
              {errorMessage(rename.error)}
            </p>
          )}
        </form>
      )}
    </li>
  )
}

function MergeForm({ transcript, onDone }: { transcript: Transcript; onDone: (message: string) => void }) {
  const { t } = useTranslation(['transcript', 'common'])
  const queryClient = useQueryClient()
  const { speakers } = transcript
  const [target, setTarget] = useState(speakers[0].id)
  const [sources, setSources] = useState<string[]>([])
  const targetId = useId()
  const merge = useMutation({
    mutationFn: () =>
      unwrap(
        api.POST('/api/v1/transcripts/{transcript_id}/speakers/merge', {
          params: { path: { transcript_id: transcript.id } },
          body: { source_speaker_ids: sources, target_speaker_id: target },
        }),
      ),
    onSuccess: (merged) => {
      queryClient.setQueryData(transcriptKey(transcript.id), merged)
      const names = speakers.filter((s) => sources.includes(s.id)).map(speakerName)
      const into = speakerName(speakers.find((s) => s.id === target))
      onDone(t('speakers.merged', { names: names.join(', '), into }))
    },
  })
  const candidates = speakers.filter((s) => s.id !== target)
  const chosen = sources.filter((id) => id !== target)

  function toggle(id: string, checked: boolean) {
    setSources((current) => (checked ? [...current, id] : current.filter((s) => s !== id)))
  }

  return (
    <form
      className={styles.merge}
      onSubmit={(event) => {
        event.preventDefault()
        if (chosen.length > 0) merge.mutate()
      }}
    >
      <div className="field">
        <label htmlFor={targetId}>{t('speakers.keep')}</label>
        <select
          id={targetId}
          className="input"
          value={target}
          onChange={(event) => {
            setTarget(event.target.value)
            setSources((current) => current.filter((id) => id !== event.target.value))
          }}
        >
          {speakers.map((s) => (
            <option key={s.id} value={s.id}>
              {speakerName(s)}
            </option>
          ))}
        </select>
      </div>
      <fieldset className={styles.sources}>
        <legend className="field-label">{t('speakers.join')}</legend>
        {candidates.map((s) => (
          <label key={s.id} className={styles.check}>
            <input type="checkbox" checked={chosen.includes(s.id)} onChange={(e) => toggle(s.id, e.target.checked)} />
            {speakerName(s)}
          </label>
        ))}
      </fieldset>
      <p className={styles.detail}>
        {t('speakers.mergeText')}
      </p>
      {merge.isError && (
        <p className="alert alert-error" role="alert">
          {errorMessage(merge.error)}
        </p>
      )}
      <div className={styles.actions}>
        <button type="submit" className="btn btn-primary btn-sm" disabled={merge.isPending || chosen.length === 0}>
          {t('speakers.mergeSubmit')}
        </button>
        <button type="button" className="btn btn-secondary btn-sm" onClick={() => onDone('')}>
          {t('common:cancel')}
        </button>
      </div>
    </form>
  )
}
