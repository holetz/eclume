import { useId, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { ApiError, errorMessage } from '../../api/problem'
import { hms } from './markers'
import { splitBoundaries, splitPreview, useSegmentSplit, useTranscriptWords } from './segmentSplit'
import { speakerName, type Segment } from './segments'
import styles from './TranscriptView.module.css'

interface SegmentSplitterProps {
  transcriptId: string
  segment: Segment
  label: string
  onClose: () => void
}

/**
 * Splitting a segment in two: the words as split points, a preview of both parts and a speaker per
 * part. The words and the `base_revision` come from a fresh read of the transcript with words.
 */
export function SegmentSplitter({ transcriptId, segment, label, onClose }: SegmentSplitterProps) {
  const { t } = useTranslation(['transcript', 'common'])
  const words = useTranscriptWords(transcriptId)
  const split = useSegmentSplit(transcriptId, segment.id)
  const [atWord, setAtWord] = useState<number | null>(null)
  const [firstSpeaker, setFirstSpeaker] = useState(segment.speaker_id)
  const [secondSpeaker, setSecondSpeaker] = useState(segment.speaker_id)
  const firstId = useId()
  const secondId = useId()

  const current = words.data?.segments.find((s) => s.id === segment.id)
  const boundaries = current ? new Set(splitBoundaries(current)) : new Set<number>()
  const preview = current && atWord !== null ? splitPreview(current, atWord) : null

  function submit(event: FormEvent) {
    event.preventDefault()
    if (!words.data || atWord === null || !preview) return
    split.mutate(
      {
        base_revision: words.data.revision,
        at_word: atWord,
        first_speaker_id: firstSpeaker,
        second_speaker_id: secondSpeaker,
      },
      {
        onSuccess: onClose,
        onError: (error) => {
          if (error instanceof ApiError && error.code === 'transcript_changed') setAtWord(null)
        },
      },
    )
  }

  let content
  if (words.isPending) content = <p className="text-muted">{t('segmentSplit.loading')}</p>
  else if (words.isError) content = <p className="alert alert-error">{errorMessage(words.error)}</p>
  else if (!current) content = <p className="alert alert-error">{t('segmentSplit.gone')}</p>
  else if (!current.words?.length) content = <p className="text-muted">{t('segmentSplit.noWords')}</p>
  else
    content = (
      <>
        <p className={styles.hint}>{t('segmentSplit.choose')}</p>
        <p className={styles.splitWords} role="group" aria-label={t('segmentSplit.points')}>
          {current.words.map((word, index) =>
            boundaries.has(index) ? (
              <button
                key={index}
                type="button"
                className={`${styles.splitWord} btn btn-ghost btn-sm`}
                aria-pressed={atWord === index}
                aria-label={t('segmentSplit.before', { n: index + 1, word: word.text })}
                onClick={() => setAtWord(index)}
              >
                {atWord === index && <span aria-hidden="true">│ </span>}
                {word.text}
              </button>
            ) : (
              <span key={index} className={styles.splitWord}>
                {word.text}
              </span>
            ),
          )}
        </p>
        {preview && (
          <ol className={styles.splitParts} aria-label={t('segmentSplit.preview')}>
            {preview.map((part, index) => (
              <li key={index}>
                <span className="timecode">
                  {hms(part.start_ms)}–{hms(part.end_ms)}
                </span>{' '}
                {part.text}
              </li>
            ))}
          </ol>
        )}
        <div className={styles.editorActions}>
          {(
            [
              [firstId, 'segmentSplit.firstSpeaker', firstSpeaker, setFirstSpeaker],
              [secondId, 'segmentSplit.secondSpeaker', secondSpeaker, setSecondSpeaker],
            ] as const
          ).map(([id, key, value, set]) => (
            <div className="field" key={id}>
              <label htmlFor={id}>{t(key)}</label>
              <select id={id} className="input" value={value} onChange={(event) => set(event.target.value)}>
                {words.data.speakers.map((s) => (
                  <option key={s.id} value={s.id}>
                    {speakerName(s)}
                  </option>
                ))}
              </select>
            </div>
          ))}
        </div>
      </>
    )

  const ready = Boolean(preview) && !split.isPending
  return (
    <form
      className={styles.editor}
      aria-label={label}
      onSubmit={submit}
      onKeyDown={(event) => {
        if (event.key === 'Escape') onClose()
      }}
    >
      {content}
      {split.isError && (
        <p className="alert alert-error" role="alert">
          {split.error instanceof ApiError && split.error.status === 422
            ? t('segmentSplit.refused')
            : errorMessage(split.error)}
        </p>
      )}
      <div className={styles.editorActions}>
        {current?.words?.length ? (
          <button type="submit" className="btn btn-primary btn-sm" disabled={!ready}>
            {split.isPending ? t('segmentSplit.applying') : t('segmentSplit.apply')}
          </button>
        ) : null}
        <button type="button" className="btn btn-secondary btn-sm" onClick={onClose}>
          {t('common:cancel')}
        </button>
      </div>
    </form>
  )
}
