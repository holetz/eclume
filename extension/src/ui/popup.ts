import type { State, UiError } from '../background/service.ts'
import { named, t } from './text.ts'
import { type Send, button, callSection, chooseSite, connectionLine, el, outcomeSection, redrawer, siteBox, trackSection, unsavedLine } from './view.ts'

const root = document.getElementById('app') as HTMLElement
let state: State | null = null
/** Why the last thing asked here was not done. */
let problem: UiError | null = null
/** The worker could not say what is stored. */
let unreadable = false

const send: Send = async (message) => {
  const reply = (await chrome.runtime.sendMessage(message).catch(() => ({ error: 'failed' }))) as { error?: UiError } | undefined
  problem = reply?.error ?? null
  await load()
  draw()
  return reply
}
const settings = () => chrome.runtime.openOptionsPage()

const draw = redrawer(root, () => {
  const unread = unreadable && el('p', { className: 'problem' }, named('error', 'unreadable'))
  if (!state) return [unread, unreadable && button(t('open_settings'), settings)]
  const { sites } = state
  return [
    unread,
    connectionLine(state),
    problem !== null && el('p', { className: 'problem' }, named('error', problem)),
    state.connection && callSection(state, send, () => draw()),
    state.connection && state.app?.allowed === false && el('p', { className: 'muted' }, t('app_ask')),
    state.connection && el('section', {}, el('h2', {}, t('sites')), ...sites.flatMap((site) => {
      // Asking the browser for a site closes this popup in some systems, so it is done in the settings page.
      const box = siteBox(`site-${site.id}`, site.enabled && site.allowed, (wanted) =>
        void (wanted && !site.allowed ? settings() : chooseSite(send, () => draw(), site.id, 'enabled', wanted)))
      return [el('label', {}, box, t('site_on', site.name)), unsavedLine(send, () => draw(), site.id, 'enabled', site.enabled)]
    })),
    trackSection(state, send, () => draw()),
    outcomeSection(state),
    button(t('open_settings'), settings, state.connection ? '' : 'primary'),
  ]
})

async function load(): Promise<void> {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true })
  const reply = (await chrome.runtime.sendMessage({ type: 'ui/state', tabId: tab?.id ?? null }).catch(() => ({ error: 'failed' }))) as State | { error: string }
  unreadable = 'error' in reply
  if (!('error' in reply)) state = reply
  draw()
}

document.documentElement.lang = chrome.i18n.getUILanguage()
void load()
setInterval(() => void load(), 1_000)
