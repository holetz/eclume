import { parseAddress } from '../core/address.ts'
import type { ConnectError, State, UiError } from '../background/service.ts'
import { named, t } from './text.ts'
import { type Send, button, chooseSite, connectionLine, el, outcomeSection, redrawer, siteBox, trackSection, unsavedLine } from './view.ts'

const status = document.getElementById('status') as HTMLElement
const formRoot = document.getElementById('connect') as HTMLElement
const lists = document.getElementById('lists') as HTMLElement
let state: State | null = null
/** The worker could not say what is stored. */
let unreadable = false
/** Why the last thing asked of the connection, or of a call that waits, was not done. */
const problems: Record<'connection' | 'track', UiError | null> = { connection: null, track: null }
const refused = new Set<string>()

const ask: Send = (message) => chrome.runtime.sendMessage<unknown, unknown>(message).catch(() => ({ error: 'failed' }))
const send: Send = async (message) => {
  const reply = await ask(message)
  await load()
  return reply
}

/** A press whose failure is said beside it until the next one. */
const press = (where: 'connection' | 'track'): Send => async (message) => {
  const reply = (await ask(message)) as { error?: UiError } | undefined
  problems[where] = reply?.error ?? null
  await load()
  return reply
}
const errorLine = (error: UiError | null) => error !== null && el('p', { className: 'problem' }, named('error', error))

/** One exact set of origins, asked at the person's click. Nothing is asked for every site. */
async function permit(origins: string[]): Promise<boolean> {
  return chrome.permissions.request({ origins }).catch(() => false)
}

/** Also asked at the click. Taken back, the desktop app is told nothing more. */
async function allowApp(wanted: boolean): Promise<void> {
  const app = { permissions: ['nativeMessaging'] } satisfies chrome.permissions.Permissions
  if (wanted ? await chrome.permissions.request(app).catch(() => false) : await chrome.permissions.remove(app).catch(() => false)) await load()
  else drawLists()
}

function connectForm(): HTMLElement {
  const address = el('input', { id: 'address', required: true, autocomplete: 'off', spellcheck: false })
  const code = el('input', { id: 'code', autocomplete: 'off', spellcheck: false })
  const token = el('input', { id: 'token', type: 'password', autocomplete: 'off' })
  const problem = el('div', { id: 'problem', className: 'problem' })
  problem.setAttribute('role', 'alert')
  const submit = el('button', { type: 'submit', className: 'primary' }, t('connect'))
  address.addEventListener('input', () => {
    const parsed = parseAddress(address.value)
    if ('origin' in parsed && parsed.code) code.value = parsed.code
  })
  const fail = (error: ConnectError | 'failed', origin?: string) => {
    problem.replaceChildren(el('p', {}, named('error', error)))
    if (error === 'unreachable' && origin) problem.append(button(t('open_server'), () => chrome.tabs.create({ url: origin })))
  }
  const form = el('form', { noValidate: true },
    el('label', { htmlFor: 'address' }, t('address')), address,
    el('label', { htmlFor: 'code' }, t('code')), code, el('p', { className: 'muted' }, t('code_hint')),
    el('details', {}, el('summary', {}, t('use_token')), el('label', { htmlFor: 'token' }, t('token')), token),
    problem, el('div', { className: 'row' }, submit))
  form.addEventListener('submit', (event) => {
    event.preventDefault()
    const parsed = parseAddress(address.value)
    if ('error' in parsed) return fail(parsed.error)
    if (!code.value.trim() && !token.value.trim()) return fail('missing')
    // First, and with nothing awaited before it: the browser only asks during the click.
    const allowed = permit([`${parsed.origin}/*`])
    submit.disabled = true
    submit.textContent = t('connecting')
    problem.replaceChildren()
    void allowed
      .then(async (yes) => {
        if (!yes) return fail('permission')
        const reply = (await send({ type: 'ui/connect', address: parsed.origin, code: code.value, token: token.value })) as { ok?: true; error?: ConnectError | 'failed' }
        if (reply.error) return fail(reply.error, parsed.origin)
        for (const input of [address, code, token]) input.value = ''
        // A disconnect that was not saved is about the connection just replaced.
        problems.connection = null
        drawStatus()
        const open = formRoot.querySelector('details.change')
        if (open instanceof HTMLDetailsElement) open.open = false
      })
      .catch(() => fail('failed'))
      .finally(() => {
        submit.disabled = false
        submit.textContent = t('connect')
      })
  })
  return form
}

const drawStatus = redrawer(status, () => [errorLine(unreadable ? 'unreadable' : null), state && connectionLine(state), errorLine(problems.connection)])
const drawLists = redrawer(lists, () => {
  if (!state) return []
  return [
    state.connection && el('section', {}, el('h2', {}, t('sites')), ...state.sites.flatMap((site) => {
      const choose = (what: 'enabled' | 'captions', wanted: boolean) => chooseSite(send, () => drawLists(), site.id, what, wanted)
      const turnOn = async () => {
        const yes = await permit(site.origins)
        if (yes) refused.delete(site.id)
        else refused.add(site.id)
        if (yes) await choose('enabled', true)
        else await load()
      }
      const on = siteBox(`site-${site.id}`, site.enabled && site.allowed, (wanted) => void (wanted ? turnOn() : choose('enabled', false)))
      const captions = siteBox(`captions-${site.id}`, site.captions, (wanted) => void choose('captions', wanted))
      return [
        el('label', {}, on, t('site_on', site.name)),
        unsavedLine(send, () => drawLists(), site.id, 'enabled', site.enabled),
        refused.has(site.id) && !site.allowed && el('p', { className: 'problem' }, t('site_refused', site.name)),
        site.enabled && !site.allowed && el('p', { className: 'problem' }, t('site_blocked'), ' ', button(t('allow'), turnOn)),
        site.enabled && site.allowed && el('label', { className: 'sub' }, captions, t('site_captions')),
        site.enabled && site.allowed && unsavedLine(send, () => drawLists(), site.id, 'captions', site.captions),
        site.enabled && site.allowed && el('p', { className: 'muted sub' }, t('site_captions_hint')),
      ]
    })),
    state.connection && state.app && el('section', {}, el('h2', {}, t('app')),
      el('label', {}, siteBox('app', state.app.allowed, (wanted) => void allowApp(wanted)), t('app_on')),
      el('p', { className: 'muted sub' }, t('app_hint')),
      state.app.allowed && state.app.found === null && el('p', { className: 'muted sub' }, t('app_waiting')),
      state.app.allowed && state.app.found === false && el('p', { className: 'problem' }, named('error', 'no-app'), ' ', button(t('retry'), () => send({ type: 'ui/app' })))),
    errorLine(problems.track),
    trackSection(state, press('track'), () => drawLists()),
    outcomeSection(state),
  ]
})

/** Until then the worker is left alone, so the browser stops it: only its next one can talk to the app. */
let quietUntil = 0
const WORKER_STOPS_MS = 40_000

let connected: boolean | null = null
async function load(): Promise<void> {
  const reply = (await chrome.runtime.sendMessage({ type: 'ui/state', tabId: null }).catch(() => ({ error: 'failed' }))) as State | { error: string }
  unreadable = 'error' in reply
  if (!('error' in reply)) {
    state = reply
    // Done after all, here or in the popup: there is nothing left to say about it.
    if (!state.connection) problems.connection = null
    if (state.tracks.length === 0) problems.track = null
  }
  drawStatus()
  drawLists()
  if (state?.app?.allowed && state.app.found === null && Date.now() >= quietUntil) {
    quietUntil = Date.now() + WORKER_STOPS_MS
    await ask({ type: 'ui/app' })
  }
  if (!state) return
  // The form is drawn again only when it changes shape, so what is being typed stays.
  if (connected === (state.connection !== null)) return
  connected = state.connection !== null
  formRoot.replaceChildren(
    ...(connected
      ? [
          el('div', { className: 'row' }, button(t('disconnect'), () => press('connection')({ type: 'ui/disconnect' }), 'danger')),
          el('p', { className: 'muted' }, t('disconnect_hint')),
          el('details', { className: 'change' }, el('summary', {}, t('change_server')), connectForm()),
        ]
      : [connectForm()]),
  )
}

document.documentElement.lang = chrome.i18n.getUILanguage()
document.title = t('short_name')
;(document.getElementById('server-heading') as HTMLElement).textContent = t('connection')
void load()
setInterval(() => {
  if (!state?.app?.allowed || state.app.found !== null || Date.now() >= quietUntil || Date.now() < quietUntil - WORKER_STOPS_MS + 3_000) void load()
}, 1_000)
