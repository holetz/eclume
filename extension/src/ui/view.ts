import type { State, TrackView } from '../background/service.ts'
import type { UiMessage } from '../background/messages.ts'
import { named, t } from './text.ts'

export type Send = (message: UiMessage) => Promise<unknown>

type Child = Node | string | null | false
/** Text only ever enters as text: titles and names come from pages nobody controls. */
export function el<K extends keyof HTMLElementTagNameMap>(tag: K, props: Partial<HTMLElementTagNameMap[K]> = {}, ...children: Child[]): HTMLElementTagNameMap[K] {
  const node = Object.assign(document.createElement(tag), props)
  node.append(...children.filter((child) => child !== null && child !== false))
  return node
}

export function button(text: string, press: () => unknown, className = ''): HTMLButtonElement {
  const node = el('button', { type: 'button', className }, text)
  node.addEventListener('click', () => void press())
  return node
}

type SiteChoice = 'enabled' | 'captions'
/** What a person chose for a site and the worker has not saved. It stays until it is saved or chosen again. */
const unsaved = new Map<string, { wanted: boolean; failed: boolean }>()

export async function chooseSite(send: Send, redraw: () => void, site: string, what: SiteChoice, wanted: boolean): Promise<void> {
  const key = `${site} ${what}`
  const choice = { wanted, failed: false }
  unsaved.set(key, choice)
  const reply = (await send({ type: 'ui/site', site, [what]: wanted })) as { error?: unknown } | undefined
  if (unsaved.get(key) !== choice) return
  if (reply?.error) choice.failed = true
  else unsaved.delete(key)
  redraw()
}

/** A box that always shows what is stored: a press changes it only once the worker has saved it. */
export function siteBox(id: string, stored: boolean, press: (wanted: boolean) => void): HTMLInputElement {
  const box = el('input', { type: 'checkbox', id, checked: stored })
  box.addEventListener('change', () => {
    const wanted = box.checked
    box.checked = stored
    press(wanted)
  })
  return box
}

/** Says, beside what is stored, the choice that is not saved. */
export function unsavedLine(send: Send, redraw: () => void, site: string, what: SiteChoice, stored: boolean): HTMLElement | null {
  const key = `${site} ${what}`
  const choice = unsaved.get(key)
  if (!choice?.failed) return null
  if (choice.wanted === stored) {
    unsaved.delete(key)
    return null
  }
  return el('p', { className: 'problem' }, t(choice.wanted ? 'unsaved_on' : 'unsaved_off'), ' ',
    button(t('retry'), () => chooseSite(send, redraw, site, what, choice.wanted)))
}

/** What was asked to be deleted is deleted at the second press: it cannot be undone. */
const asked = new Set<string>()
function deleteButton(id: string, text: string, press: () => unknown, redraw: () => void, confirm: 'confirm_delete' | 'confirm_forget' = 'confirm_delete'): HTMLButtonElement {
  const sure = asked.has(id)
  return button(sure ? t(confirm) : text, () => {
    if (sure) {
      asked.delete(id)
      return press()
    }
    asked.add(id)
    redraw()
  }, 'danger')
}

export function callSection(state: State, send: Send, redraw: () => void): HTMLElement {
  const { call } = state
  if (!call) return el('section', {}, el('h2', {}, t('this_call')), el('p', { className: 'muted' }, t('no_call')))
  const status = !call.capturing
    ? t(state.connection ? 'badge_off' : 'badge_disconnected')
    : call.reading === 'reading' ? t('badge_on') : t(`badge_${call.reading.replace('-', '_') as 'captions_off' | 'no_captions' | 'no_names'}`)
  const act = (action: 'on' | 'off' | 'erase') => send({ type: 'ui/call', call: call.id, action })
  return el('section', {},
    el('h2', {}, t('this_call')),
    el('p', { className: 'title' }, call.title ?? t('untitled')),
    el('p', { className: call.capturing ? (call.reading === 'reading' ? 'on' : 'problem') : 'muted' }, status),
    el('p', { className: 'muted' }, t('captions_read', call.turns), '. ', t('call_kept')),
    el('div', { className: 'row' },
      button(t(call.off ? 'badge_turn_on' : 'badge_turn_off'), () => act(call.off ? 'on' : 'off'), 'primary'),
      call.turns > 0 && deleteButton(call.id, t('erase'), () => act('erase'), redraw)))
}

function trackStatus(track: TrackView, origin: string | undefined): string {
  if (track.deleting) return track.other === null ? t('track_deleting') : t('track_deleting_other', track.other)
  if (track.other !== null) return t(track.other === origin ? 'track_other_account' : 'track_other', track.other)
  return track.problem ? named('problem', track.problem) : t('track_waiting')
}

const when = (at: number) => new Intl.DateTimeFormat(chrome.i18n.getUILanguage(), { dateStyle: 'short', timeStyle: 'short' }).format(at)

export function trackSection(state: State, send: Send, redraw: () => void): HTMLElement | null {
  if (state.tracks.length === 0) return null
  const act = (track: string, action: 'retry' | 'delete' | 'forget') => send({ type: 'ui/track', track, action })
  return el('section', {}, el('h2', {}, t('tracks')), el('ul', {}, ...state.tracks.map((track) =>
    el('li', {},
      el('p', { className: 'title' }, track.title ?? t('untitled')),
      el('p', { className: 'muted' }, when(track.startedAt)),
      el('p', { className: track.problem || track.other !== null ? 'problem' : 'muted' }, trackStatus(track, state.connection?.origin)),
      // The server may never answer again: the person can stop waiting for it.
      track.deleting && (track.other !== null || track.problem !== null) && el('div', { className: 'row' },
        deleteButton(track.id, t('forget'), () => act(track.id, 'forget'), redraw, 'confirm_forget')),
      !track.deleting && el('div', { className: 'row' },
        track.other === null && track.problem !== null && button(t('retry'), () => act(track.id, 'retry')),
        deleteButton(track.id, t('delete'), () => act(track.id, 'delete'), redraw))))))
}

export function outcomeSection(state: State): HTMLElement | null {
  if (state.outcomes.length === 0) return null
  return el('section', {}, el('h2', {}, t('recent')), el('ul', {}, ...state.outcomes.slice(0, 3).map((o) =>
    el('li', {}, el('p', { className: 'title' }, o.title ?? t('untitled')), el('p', { className: o.result === 'sent' ? 'muted' : 'problem' }, `${when(o.endedAt)} · ${named('outcome', o.result)}`)))))
}

export function connectionLine(state: State): HTMLElement {
  const { connection } = state
  if (!connection) return el('p', { className: 'problem' }, t('not_connected'))
  if (connection.rejected) return el('p', { className: 'problem' }, t('connection_rejected'))
  if (!connection.allowed) return el('p', { className: 'problem' }, t('connection_blocked'))
  return el('p', {}, t('connected_to', connection.origin), connection.account ? ` (${connection.account})` : '')
}

/** Redraws only when something changed, so a press or the focus is not lost under the pointer. */
export function redrawer(root: HTMLElement, build: () => Child[]): () => void {
  let last = ''
  return () => {
    const next = el('div', {}, ...build())
    const signature = Array.from(next.querySelectorAll('*'), (n) => `${n.tagName}.${n.className}.${n.childElementCount ? '' : (n.textContent ?? '')}.${(n as HTMLInputElement).checked ?? ''}`).join('|')
    if (signature === last) return
    last = signature
    root.replaceChildren(...next.childNodes)
  }
}
