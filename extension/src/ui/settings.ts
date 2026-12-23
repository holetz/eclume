import { parseAddress } from '../core/address.ts'
import type { ConnectError, State } from '../background/service.ts'
import { named, t } from './text.ts'
import { type Send, button, connectionLine, el, outcomeSection, redrawer, trackSection } from './view.ts'

const status = document.getElementById('status') as HTMLElement
const formRoot = document.getElementById('connect') as HTMLElement
const lists = document.getElementById('lists') as HTMLElement
let state: State | null = null
const refused = new Set<string>()

const send: Send = async (message) => {
  const reply: unknown = await chrome.runtime.sendMessage(message)
  await load()
  return reply
}

/** One exact set of origins, asked at the person's click. Nothing is asked for every site. */
async function ask(origins: string[]): Promise<boolean> {
  return chrome.permissions.request({ origins }).catch(() => false)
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
    const allowed = ask([`${parsed.origin}/*`])
    submit.disabled = true
    submit.textContent = t('connecting')
    problem.replaceChildren()
    void allowed
      .then(async (yes) => {
        if (!yes) return fail('permission')
        const reply = (await send({ type: 'ui/connect', address: parsed.origin, code: code.value, token: token.value })) as { ok?: true; error?: ConnectError | 'failed' }
        if (reply.error) return fail(reply.error, parsed.origin)
        for (const input of [address, code, token]) input.value = ''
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

const drawStatus = redrawer(status, () => (state ? [connectionLine(state)] : []))
const drawLists = redrawer(lists, () => {
  if (!state) return []
  return [
    state.connection && el('section', {}, el('h2', {}, t('sites')), ...state.sites.flatMap((site) => {
      const on = el('input', { type: 'checkbox', id: `site-${site.id}`, checked: site.enabled && site.allowed })
      const turnOn = async () => {
        const yes = await ask(site.origins)
        if (yes) refused.delete(site.id)
        else refused.add(site.id)
        if (yes) await send({ type: 'ui/site', site: site.id, enabled: true })
        else await load()
      }
      on.addEventListener('change', () => {
        if (!on.checked) return void send({ type: 'ui/site', site: site.id, enabled: false })
        on.checked = false
        void turnOn()
      })
      const captions = el('input', { type: 'checkbox', id: `captions-${site.id}`, checked: site.captions })
      captions.addEventListener('change', () => void send({ type: 'ui/site', site: site.id, captions: captions.checked }))
      return [
        el('label', {}, on, t('site_on', site.name)),
        refused.has(site.id) && !site.allowed && el('p', { className: 'problem' }, t('site_refused', site.name)),
        site.enabled && !site.allowed && el('p', { className: 'problem' }, t('site_blocked'), ' ', button(t('allow'), turnOn)),
        site.enabled && site.allowed && el('label', { className: 'sub' }, captions, t('site_captions')),
        site.enabled && site.allowed && el('p', { className: 'muted sub' }, t('site_captions_hint')),
      ]
    })),
    trackSection(state, send, () => drawLists()),
    outcomeSection(state),
  ]
})

let connected: boolean | null = null
async function load(): Promise<void> {
  const reply = (await chrome.runtime.sendMessage({ type: 'ui/state', tabId: null })) as State | { error: string }
  if ('error' in reply) return
  state = reply
  drawStatus()
  drawLists()
  // The form is drawn again only when it changes shape, so what is being typed stays.
  if (connected === (state.connection !== null)) return
  connected = state.connection !== null
  formRoot.replaceChildren(
    ...(connected
      ? [
          el('div', { className: 'row' }, button(t('disconnect'), () => send({ type: 'ui/disconnect' }), 'danger')),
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
setInterval(() => void load(), 1_000)
