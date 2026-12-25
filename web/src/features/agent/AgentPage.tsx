import { useContext, useEffect, useId, useRef, type ChangeEvent, type FormEvent } from 'react'
import { Trans, useTranslation } from 'react-i18next'
import { FileText, Paperclip, X } from 'lucide-react'
import ReactMarkdown from 'react-markdown'
import { Link, UNSAFE_DataRouterContext as DataRouterContext, useParams } from 'react-router'
import { useQueryClient } from '@tanstack/react-query'
import { StaleSessionError } from '../../api/client'
import { ApiError, errorMessage } from '../../api/problem'
import { useHelpTopic } from '../../app/help'
import { postLateNotice } from '../../app/lateNotice'
import { SAFE_MARKDOWN } from '../../app/markdown'
import { isTransient } from '../../app/polling'
import { i18n } from '../../i18n'
import { PageHead } from '../../app/PageHead'
import {
  ACCEPTED_FILES,
  fileUrl,
  isActive,
  MAX_ATTACHMENTS,
  MAX_FILE_BYTES,
  MAX_QUESTION,
  sessionKey,
  sizeLabel,
  useAgentMessage,
  useAgentSession,
  useAskAgent,
  useAttachFile,
  useCreateSession,
  useRecentSessions,
  useRemoveFile,
  type AgentFile,
  type AgentMessage,
  type AgentSessionDetail,
} from './agent'
import { ActionCard } from './ActionCard'
import styles from './AgentPage.module.css'
import { useSkills } from './skills'
import { NEW, useAgentWork, type Work } from './work'

const EXAMPLES = ['page.example1', 'page.example2', 'page.example3'] as const

function queriesNote(message: AgentMessage): string {
  return i18n.t('agent:answer.queries', { count: message.queries })
}

function failure(message: AgentMessage): string {
  if (message.error?.code === 'no_provider') {
    return i18n.t('agent:answer.noProvider')
  }
  if (message.error?.code === 'agent_expired') return i18n.t('agent:answer.expired')
  return message.error?.message ?? i18n.t('agent:answer.failed')
}

/** One conversation file: the name with a download link, and the size. */
function FileChip({ file, onRemove, busy }: { file: AgentFile; onRemove?: () => void; busy?: boolean }) {
  const { t } = useTranslation('agent')
  const unreadable = file.direction === 'input' && file.text_chars === 0
  return (
    <li className={styles.file}>
      <FileText aria-hidden="true" size={14} />
      <a href={fileUrl(file)} download={file.name}>
        {file.name}
      </a>
      <span className="text-muted">{sizeLabel(file.size_bytes)}</span>
      {unreadable && <span className={styles.warn}>{t('file.unreadable')}</span>}
      {onRemove && (
        <button
          type="button"
          className="btn btn-ghost btn-sm"
          aria-label={t('file.remove', { name: file.name })}
          disabled={busy}
          onClick={onRemove}
        >
          <X aria-hidden="true" size={14} />
        </button>
      )}
    </li>
  )
}

function Files({ files, label }: { files: AgentFile[]; label: string }) {
  if (files.length === 0) return null
  return (
    <ul className={styles.files} aria-label={label}>
      {files.map((file) => (
        <FileChip key={file.id} file={file} />
      ))}
    </ul>
  )
}

function Answer({ message, onRetry }: { message: AgentMessage; onRetry: () => void }) {
  const { t } = useTranslation('agent')
  const query = useAgentMessage(message)
  const current = query.data ?? message
  const gone = query.error instanceof ApiError && query.error.status === 404
  return (
    <div className="msg msg-agent">
      <span className="msg-who">{t('answer.who')}</span>
      {gone ? (
        <span className={styles.error}>{t('answer.gone')}</span>
      ) : query.isError && !isTransient(query.error) ? (
        <span className={styles.error}>{errorMessage(query.error)}</span>
      ) : isActive(current) ? (
        <span className={styles.working} aria-label={t('answer.working')}>
          {t('answer.working')}
        </span>
      ) : current.status === 'failed' ? (
        <span className={styles.error}>
          {failure(current)}{' '}
          <button type="button" className="btn btn-ghost btn-sm" onClick={onRetry}>
            {t('answer.retry')}
          </button>
        </span>
      ) : (
        <>
          <div className={styles.answer}>
            <ReactMarkdown components={SAFE_MARKDOWN}>{current.content}</ReactMarkdown>
          </div>
          <Files files={current.files} label={t('answer.generated')} />
          {current.actions.map((action) => (
            <ActionCard key={action.id} action={action} />
          ))}
          {current.sources.length > 0 && (
            <ul className={styles.sources} aria-label={t('answer.sources')}>
              {current.sources.map((source) => (
                <li key={source.recording_id}>
                  <Link to={`/gravacoes/${source.recording_id}`}>{source.title}</Link>
                </li>
              ))}
            </ul>
          )}
          <span className="msg-note">{queriesNote(current)}</span>
        </>
      )}
    </div>
  )
}

/** The recent conversations, alongside: the current one lit, the new one and the shortcut to all. */
function RecentSessions({ current }: { current?: string }) {
  const { t } = useTranslation('agent')
  const recent = useRecentSessions()
  const items = recent.data?.items ?? []
  return (
    <nav className={styles.aside} aria-label={t('recent.label')}>
      <Link to="/agente" className="btn btn-secondary btn-sm">
        {t('newConversation')}
      </Link>
      {items.length > 0 ? (
        <ul className={styles.recent}>
          {items.map((session) => (
            <li key={session.id}>
              <Link to={`/agente/${session.id}`} aria-current={session.id === current ? 'page' : undefined}>
                {session.title || t('untitled')}
              </Link>
            </li>
          ))}
        </ul>
      ) : (
        !recent.isPending && <p className="text-muted">{t('recent.none')}</p>
      )}
      <Link to="/agente/conversas" className={styles.all}>
        {t('recent.all')}
      </Link>
    </nav>
  )
}

/**
 * The Agente screen: a stored conversation about the recordings and attached files, with the recent
 * conversations alongside. With no conversation in the route, the first question (or attachment) opens one.
 */
export function AgentPage() {
  useHelpTopic('agente')
  const { t } = useTranslation('agent')
  const { sessionId } = useParams()
  const { router } = useContext(DataRouterContext)!
  const queryClient = useQueryClient()
  const session = useAgentSession(sessionId)
  const create = useCreateSession()
  const ask = useAskAgent()
  const attach = useAttachFile()
  const remove = useRemoveFile()
  const skills = useSkills()
  const enabledSkills = (skills.data?.items ?? []).filter((skill) => skill.enabled)
  const key = sessionId ?? NEW
  const [inHand, work] = useAgentWork(key)
  const { text, skill, creating, sending, uploading, sendError, uploadError } = inHand
  const logRef = useRef<HTMLDivElement>(null)
  const fileRef = useRef<HTMLInputElement>(null)
  const fieldId = useId()

  const detail = session.data
  const messages = detail?.messages ?? []
  const pending = detail?.pending_files ?? []
  const busy = creating || sending
  const missing = session.error instanceof ApiError && session.error.status === 404

  useEffect(() => {
    const log = logRef.current
    if (log) log.scrollTop = log.scrollHeight
  }, [messages.length])

  // A request below can end with this page gone or showing another conversation. It writes to the entry it started in
  // and asks the router where the person is now: what is rendered lags behind while the code of a page loads.

  /** The conversation the address names now: its id, `NEW`, or null outside the conversation screens. */
  function onShow(): string | null {
    const match = router.state.matches.at(-1)
    return match?.route.path === '/agente/:sessionId?' ? (match.params.sessionId ?? NEW) : null
  }

  /** The id of this screen's conversation, created first when it has none. */
  async function ensureSession(): Promise<string> {
    if (sessionId) return sessionId
    work.set(NEW, { creating: true })
    try {
      const { id } = await create.mutateAsync('')
      if (!work.live()) throw new StaleSessionError()
      work.created(id, () => {
        if (onShow() === NEW) void router.navigate(`/agente/${id}`, { replace: true, flushSync: true })
      })
      return id
    } catch (error) {
      work.set(NEW, { creating: false })
      throw error
    }
  }

  /**
   * What failed stays with its conversation. The shell says it too when no saved conversation is on the screen, unless
   * it failed on the new-conversation screen on show, whose composer says it.
   */
  function fail(at: string, change: Partial<Work>, error: unknown, notice: (title: string) => string) {
    // The conversation was deleted meanwhile, or the session ended.
    if (!work.has(at)) return
    work.set(at, change)
    const shown = onShow()
    if (shown === at || (shown !== null && shown !== NEW) || error instanceof StaleSessionError) return
    const title = queryClient.getQueryData<AgentSessionDetail>(sessionKey(at))?.title
    postLateNotice(notice(title || i18n.t(at === NEW ? 'agent:newConversation' : 'agent:untitled')))
  }

  async function submit(message: string, attachments: string[] = pending.map((file) => file.id), typed = false) {
    const question = message.trim()
    const current = work.get(key)
    if (!question || current.creating || current.sending) return
    work.set(key, { sending: true, sendError: null, uploadError: null })
    let at = key
    try {
      at = await ensureSession()
      // A typed `/name` wins over the picker: the server reads the prefix.
      const chosen = question.startsWith('/') ? undefined : skill || undefined
      await ask.mutateAsync({ sessionId: at, message: question, attachments, skill: chosen })
      if (!work.has(at)) return
      // Only the text that was sent goes, and only if it was not edited meanwhile.
      const sent = typed && work.get(at).text.trim() === question
      work.set(at, { sending: false, ...(sent && { text: '' }) })
    } catch (error) {
      fail(at, { sending: false, sendError: () => errorMessage(error) }, error, (title) =>
        i18n.t('agent:late.question', { title }),
      )
    }
  }

  async function onFiles(event: ChangeEvent<HTMLInputElement>) {
    const chosen = Array.from(event.target.files ?? [])
    event.target.value = ''
    const current = work.get(key)
    // The same condition as the button: a file picked while the conversation is created would open a second one.
    if (chosen.length === 0 || current.creating || current.sending || current.uploading) return
    if (pending.length + chosen.length > MAX_ATTACHMENTS) {
      work.set(key, { uploadError: () => i18n.t('agent:page.maxAttachments', { max: MAX_ATTACHMENTS }) })
      return
    }
    const tooBig = chosen.find((file) => file.size > MAX_FILE_BYTES)
    if (tooBig) {
      work.set(key, { uploadError: () => i18n.t('agent:page.tooBig', { name: tooBig.name }) })
      return
    }
    work.set(key, { uploading: true, uploadError: null })
    let at = key
    const left = [...chosen]
    try {
      at = await ensureSession()
      for (const file of chosen) {
        if (!work.live()) return
        await attach.mutateAsync({ sessionId: at, file })
        left.shift()
      }
      if (work.has(at)) work.set(at, { uploading: false })
    } catch (error) {
      const names = left.map((file) => file.name).join(', ')
      fail(
        at,
        {
          uploading: false,
          uploadError: () => i18n.t('agent:page.notAttached', { names, reason: errorMessage(error) }),
        },
        error,
        (title) => i18n.t('agent:late.file', { names, title }),
      )
    }
  }

  function onSubmit(event: FormEvent) {
    event.preventDefault()
    void submit(text, undefined, true)
  }

  // "Tentar de novo" repeats the question that came before the answer, without resending attachments.
  const questionBefore = (index: number) => {
    const previous = messages[index - 1]
    return previous?.role === 'user' ? previous.content : ''
  }

  const title = sessionId ? detail?.title || t('untitled') : t('newConversation')
  const errors = [uploadError, sendError].flatMap((error) => (error ? [error()] : []))

  return (
    <div className={styles.layout}>
      <RecentSessions current={sessionId} />
      <div className={styles.page}>
        <PageHead kicker={t('kicker')} title={title} />
        <p className={`text-muted ${styles.lead}`}>
          {t('page.lead')}
        </p>
        {missing ? (
          <p className="alert alert-error" role="alert">
            <Trans t={t} i18nKey="page.missing" components={{ new: <Link to="/agente" /> }} />
          </p>
        ) : (
          <>
            <div ref={logRef} className={`chat-log ${styles.log}`} role="log" aria-live="polite" aria-label={t('page.log')}>
              {messages.length === 0 && !session.isFetching && (
                <div className={styles.examples}>
                  <span className="text-muted">{t('page.forExample')}</span>
                  {EXAMPLES.map((key) => t(key)).map((example) => (
                    <button
                      key={example}
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() => void submit(example)}
                    >
                      {example}
                    </button>
                  ))}
                </div>
              )}
              {messages.map((message, index) =>
                message.role === 'user' ? (
                  <div key={message.id} className="msg msg-user">
                    <span className="msg-who">{t('page.you')}</span>
                    {message.skill && <span className="chip">/{message.skill}</span>} {message.content}
                    <Files files={message.files} label={t('page.attachments')} />
                  </div>
                ) : (
                  <Answer key={message.id} message={message} onRetry={() => void submit(questionBefore(index), [])} />
                ),
              )}
            </div>
            <form className="composer" onSubmit={onSubmit}>
              <label htmlFor={fieldId} className="visually-hidden">
                {t('page.question')}
              </label>
              <textarea
                id={fieldId}
                className="input"
                placeholder={t('page.placeholder')}
                maxLength={MAX_QUESTION}
                value={text}
                onChange={(event) => work.set(key, { text: event.target.value })}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
                    event.preventDefault()
                    void submit(text, undefined, true)
                  }
                }}
              />
              {pending.length > 0 && (
                <ul className={styles.files} aria-label={t('page.nextAttachments')}>
                  {pending.map((file) => (
                    <FileChip key={file.id} file={file} busy={remove.isPending} onRemove={() => remove.mutate(file)} />
                  ))}
                </ul>
              )}
              {errors.map((error) => (
                <p key={error} className="alert alert-error" role="alert">
                  {error}
                </p>
              ))}
              <div className="composer-row">
                <span>{t('page.shortcut')}</span>
                {enabledSkills.length > 0 && (
                  <select
                    className={`input ${styles.skillPicker}`}
                    aria-label={t('page.skill')}
                    value={skill}
                    onChange={(event) => work.set(key, { skill: event.target.value })}
                  >
                    <option value="">{t('page.noSkill')}</option>
                    {enabledSkills.map((item) => (
                      <option key={item.id} value={item.name}>
                        /{item.name}
                      </option>
                    ))}
                  </select>
                )}
                <input
                  ref={fileRef}
                  type="file"
                  accept={ACCEPTED_FILES}
                  multiple
                  hidden
                  aria-label={t('page.filesToAttach')}
                  onChange={(event) => void onFiles(event)}
                />
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  disabled={busy || uploading || pending.length >= MAX_ATTACHMENTS}
                  onClick={() => fileRef.current?.click()}
                >
                  <Paperclip aria-hidden="true" size={14} /> {uploading ? t('page.attaching') : t('page.attach')}
                </button>
                <button type="submit" className="btn btn-primary btn-sm" disabled={busy || !text.trim()}>
                  {t('page.send')}
                </button>
              </div>
              <p className={`text-muted ${styles.hint}`}>
                <Trans t={t} i18nKey="page.hint" components={{ skill: <Link to="/agente/habilidades" /> }} />
              </p>
            </form>
          </>
        )}
      </div>
    </div>
  )
}
