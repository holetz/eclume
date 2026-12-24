import type { State, UiError } from '../background/service.ts'
import { named, t } from './text.ts'
import { type Send, button, callSection, connectionLine, el, outcomeSection, redrawer, trackSection } from './view.ts'

const root = document.getElementById('app') as HTMLElement
let state: State | null = null
/** Why the last thing asked here was not done. */
let problem: UiError | null = null

const send: Send = async (message) => {
  const reply = (await chrome.runtime.sendMessage(message).catch(() => ({ error: 'failed' }))) as { error?: UiError } | undefined
  problem = reply?.error ?? null
  await load()
}
const settings = () => chrome.runtime.openOptionsPage()

const draw = redrawer(root, () => {
  if (!state) return []
  const { sites } = state
  return [
    connectionLine(state),
    problem !== null && el('p', { className: 'problem' }, named('error', problem)),
    state.connection && callSection(state, send, () => draw()),
    state.connection && el('section', {}, el('h2', {}, t('sites')), ...sites.map((site) => {
      const box = el('input', { type: 'checkbox', checked: site.enabled && site.allowed })
      // Asking the browser for a site closes this popup in some systems, so it is done in the settings page.
      box.addEventListener('change', () => void (box.checked && !site.allowed ? settings() : send({ type: 'ui/site', site: site.id, enabled: box.checked })))
      return el('label', {}, box, t('site_on', site.name))
    })),
    trackSection(state, send, () => draw()),
    outcomeSection(state),
    button(t('open_settings'), settings, state.connection ? '' : 'primary'),
  ]
})

async function load(): Promise<void> {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true })
  const reply = (await chrome.runtime.sendMessage({ type: 'ui/state', tabId: tab?.id ?? null })) as State | { error: string }
  if ('error' in reply) return
  state = reply
  draw()
}

document.documentElement.lang = chrome.i18n.getUILanguage()
void load()
setInterval(() => void load(), 1_000)
