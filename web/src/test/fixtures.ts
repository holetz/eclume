// Contract fixtures (contracts/fixtures/), typed by the generated schema. The tests use the
// same examples the mock server serves.
import type { Schemas } from '../api/client'
import adminHealth from '../../../contracts/fixtures/admin-health.json'
import adminMe from '../../../contracts/fixtures/admin-me.json'
import adminSettings from '../../../contracts/fixtures/admin-settings.json'
import adminUserPage from '../../../contracts/fixtures/admin-user-page.json'
import agendaTypePage from '../../../contracts/fixtures/agenda-type-page.json'
import agentProviderPage from '../../../contracts/fixtures/agent-provider-page.json'
import collectionPage from '../../../contracts/fixtures/collection-page.json'
import defaultAgendaTypePage from '../../../contracts/fixtures/default-agenda-type-page.json'
import fieldPage from '../../../contracts/fixtures/field-page.json'
import markerPage from '../../../contracts/fixtures/marker-page.json'
import meViaPat from '../../../contracts/fixtures/me-via-pat.json'
import pairingCodeCreated from '../../../contracts/fixtures/pairing-code-created.json'
import pairingCodeUsed from '../../../contracts/fixtures/pairing-code-used.json'
import passwordResetInfo from '../../../contracts/fixtures/password-reset-info.json'
import passwordResetLink from '../../../contracts/fixtures/password-reset-link.json'
import personPage from '../../../contracts/fixtures/person-page.json'
import previewAgendaType from '../../../contracts/fixtures/preview-agenda-type.json'
import previewFieldRule from '../../../contracts/fixtures/preview-field-rule.json'
import agentActionProposed from '../../../contracts/fixtures/agent-action-proposed.json'
import agentFileInput from '../../../contracts/fixtures/agent-file-input.json'
import agentMessageDone from '../../../contracts/fixtures/agent-message-done.json'
import agentSession from '../../../contracts/fixtures/agent-session.json'
import agentSessionDetail from '../../../contracts/fixtures/agent-session-detail.json'
import agentTurn from '../../../contracts/fixtures/agent-turn.json'
import person from '../../../contracts/fixtures/person.json'
import privacyInfo from '../../../contracts/fixtures/privacy-info.json'
import recordingFieldValues from '../../../contracts/fixtures/recording-field-values.json'
import recordingPage from '../../../contracts/fixtures/recording-page.json'
import recordingQueued from '../../../contracts/fixtures/recording-queued.json'
import recordingSplitDone from '../../../contracts/fixtures/recording-split-done.json'
import recordingSplitQueued from '../../../contracts/fixtures/recording-split-queued.json'
import recordingTranscribed from '../../../contracts/fixtures/recording-transcribed.json'
import recordingWeekPage from '../../../contracts/fixtures/recording-week-page.json'
import searchPage from '../../../contracts/fixtures/search-page.json'
import secretList from '../../../contracts/fixtures/secret-list.json'
import serverInfo from '../../../contracts/fixtures/server-info.json'
import signupInfo from '../../../contracts/fixtures/signup-info.json'
import signupRequest from '../../../contracts/fixtures/signup-request.json'
import speakerLinked from '../../../contracts/fixtures/speaker-linked.json'
import summaryChatExchangeQueued from '../../../contracts/fixtures/summary-chat-message-queued.json'
import summaryChatPage from '../../../contracts/fixtures/summary-chat-page.json'
import summaryPage from '../../../contracts/fixtures/summary-page.json'
import summaryQueued from '../../../contracts/fixtures/summary-queued.json'
import summaryState from '../../../contracts/fixtures/summary-state.json'
import tagList from '../../../contracts/fixtures/tag-list.json'
import tokenCreated from '../../../contracts/fixtures/token-created.json'
import tokenPage from '../../../contracts/fixtures/token-page.json'
import transcript from '../../../contracts/fixtures/transcript-3-locutores.json'
import transcriptPage from '../../../contracts/fixtures/transcript-page.json'
import uploadCreated from '../../../contracts/fixtures/upload-created.json'
import uploadDeduplicated from '../../../contracts/fixtures/upload-deduplicated.json'
import uploadInProgress from '../../../contracts/fixtures/upload-in-progress.json'
import voiceprint from '../../../contracts/fixtures/voiceprint.json'
import audioRetention from '../../../contracts/fixtures/audio-retention.json'
import transcriptionPreference from '../../../contracts/fixtures/transcription-preference.json'
import voiceAssignment from '../../../contracts/fixtures/voice-assignment.json'

type Transcript = import('../api/schema.gen').operations['getTranscript']['responses'][200]['content']['application/json']

/** Deep copy, so a test can change the fixture without affecting the others. */
function fresh<T>(value: unknown): () => T {
  return () => structuredClone(value) as T
}

export const fixtures = {
  me: fresh<Schemas['Me']>({
    ...meViaPat,
    auth: { method: 'session', scopes: [], token_id: null },
  }),
  signupInfo: fresh<Schemas['SignupInfo']>(signupInfo),
  signupRequest: fresh<Schemas['SignupRequest']>(signupRequest),
  passwordResetInfo: fresh<Schemas['PasswordResetInfo']>(passwordResetInfo),
  passwordResetLink: fresh<Schemas['PasswordResetLink']>(passwordResetLink),
  recordingPage: fresh<Schemas['RecordingPage']>(recordingPage),
  recordingQueued: fresh<Schemas['Recording']>(recordingQueued),
  recordingTranscribed: fresh<Schemas['Recording']>(recordingTranscribed),
  recordingSplitQueued: fresh<Schemas['RecordingSplit']>(recordingSplitQueued),
  recordingSplitDone: fresh<Schemas['RecordingSplit']>(recordingSplitDone),
  recordingWeekPage: fresh<Schemas['RecordingPage']>(recordingWeekPage),
  recordingFieldValues: fresh<Schemas['RecordingFieldValues']>(recordingFieldValues),
  fieldPage: fresh<Schemas['FieldPage']>(fieldPage),
  markerPage: fresh<Schemas['MarkerPage']>(markerPage),
  transcript: fresh<Transcript>(transcript),
  transcriptPage: fresh<Schemas['TranscriptPage']>(transcriptPage),
  speakerLinked: fresh<Transcript['speakers'][number]>(speakerLinked),
  summaryPage: fresh<Schemas['SummaryPage']>(summaryPage),
  summaryQueued: fresh<Schemas['Summary']>(summaryQueued),
  summaryState: fresh<Schemas['SummaryState']>(summaryState),
  summaryChatPage: fresh<Schemas['SummaryChatPage']>(summaryChatPage),
  summaryChatExchangeQueued: fresh<Schemas['SummaryChatExchange']>(summaryChatExchangeQueued),
  agendaTypePage: fresh<Schemas['AgendaTypePage']>(agendaTypePage),
  agentSession: fresh<Schemas['AgentSession']>(agentSession),
  agentSessionDetail: fresh<Schemas['AgentSessionDetail']>(agentSessionDetail),
  agentFileInput: fresh<Schemas['AgentFile']>(agentFileInput),
  agentTurn: fresh<Schemas['AgentTurn']>(agentTurn),
  agentMessageDone: fresh<Schemas['AgentMessage']>(agentMessageDone),
  agentActionProposed: fresh<Schemas['AgentAction']>(agentActionProposed),
  previewFieldRule: fresh<Schemas['Preview']>(previewFieldRule),
  previewAgendaType: fresh<Schemas['Preview']>(previewAgendaType),
  tokenPage: fresh<Schemas['TokenPage']>(tokenPage),
  tokenCreated: fresh<Schemas['TokenCreated']>(tokenCreated),
  serverInfo: fresh<Schemas['ServerInfo']>(serverInfo),
  privacyInfo: fresh<Schemas['PrivacyInfo']>(privacyInfo),
  pairingCodeCreated: fresh<Schemas['PairingCode']>(pairingCodeCreated),
  pairingCodeUsed: fresh<Schemas['PairingCode']>(pairingCodeUsed),
  uploadCreated: fresh<Schemas['Upload']>(uploadCreated),
  uploadDeduplicated: fresh<Schemas['Upload']>(uploadDeduplicated),
  uploadInProgress: fresh<Schemas['Upload']>(uploadInProgress),
  adminSettings: fresh<Schemas['AdminSettings']>(adminSettings),
  adminHealth: fresh<Schemas['AdminHealth']>(adminHealth),
  agentProviderPage: fresh<Schemas['AgentProviderPage']>(agentProviderPage),
  secretList: fresh<Schemas['SecretList']>(secretList),
  defaultAgendaTypePage: fresh<Schemas['DefaultAgendaTypePage']>(defaultAgendaTypePage),
  adminMe: fresh<Schemas['AdminAccount']>(adminMe),
  adminUserPage: fresh<Schemas['AdminUserPage']>(adminUserPage),
  person: fresh<Schemas['Person']>(person),
  personPage: fresh<Schemas['PersonPage']>(personPage),
  searchPage: fresh<Schemas['SearchPage']>(searchPage),
  collectionPage: fresh<Schemas['CollectionPage']>(collectionPage),
  tagList: fresh<Schemas['TagList']>(tagList),
  voiceprint: fresh<Schemas['Voiceprint']>(voiceprint),
  voiceAssignment: fresh<Schemas['VoiceAssignment']>(voiceAssignment),
  audioRetention: fresh<Schemas['AudioRetention']>(audioRetention),
  transcriptionPreference: fresh<Schemas['TranscriptionPreference']>(transcriptionPreference),
}
