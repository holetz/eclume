import type { Badge } from './recorder.ts'
import type { Key } from '../ui/text.ts'

export interface Actions {
  turn: (off: boolean) => void
  captions: () => void
}

const COLORS = { on: '#56663a', off: '#625b52', problem: '#b8432c' }

/**
 * The sign on the page that says whether the call is being read. It is always there during a call,
 * because an installed web app hides the toolbar icon. Closed to the page: its scripts can neither read
 * it nor press its buttons.
 */
export class PageBadge {
  private readonly host: HTMLElement
  private readonly mark: HTMLElement
  private readonly label: HTMLElement
  private readonly captions: HTMLButtonElement
  private readonly toggle: HTMLButtonElement
  private readonly t: (key: Key) => string
  private off = false

  constructor(doc: Document, t: (key: Key) => string, actions: Actions) {
    this.t = t
    // Styles go through the CSSOM: the page's own policy blocks style elements and attributes.
    const element = <K extends keyof HTMLElementTagNameMap>(tag: K, style: Record<string, string>): HTMLElementTagNameMap[K] => {
      const node = doc.createElement(tag)
      for (const [name, value] of Object.entries(style)) node.style.setProperty(name, value, 'important')
      return node
    }
    this.host = element('eclume-badge' as 'div', { all: 'initial', position: 'fixed', left: '12px', bottom: '12px', 'z-index': '2147483647', display: 'block' })
    const box = element('div', { display: 'flex', 'align-items': 'center', gap: '8px', padding: '6px 10px', background: '#f7f5f2', color: '#262420', border: '2px solid #7c746a', font: '13px/1.3 Archivo, system-ui, sans-serif' })
    box.setAttribute('role', 'status')
    this.mark = element('span', { width: '10px', height: '10px', flex: 'none' })
    this.label = element('span', {})
    const button = (press: () => void) => {
      const node = element('button', { font: 'inherit', color: '#5e4c39', background: 'transparent', border: '1px solid #7c746a', padding: '2px 8px', cursor: 'pointer' })
      node.type = 'button'
      node.addEventListener('click', (event) => {
        event.stopPropagation()
        if (event.isTrusted) press()
      })
      return node
    }
    this.captions = button(actions.captions)
    this.captions.textContent = t('badge_turn_captions_on')
    this.toggle = button(() => actions.turn(!this.off))
    box.append(this.mark, this.label, this.captions, this.toggle)
    this.host.attachShadow({ mode: 'closed' }).append(box)
  }

  show(doc: Document, badge: Badge | null): void {
    if (!badge) return this.host.remove()
    const { state, reason, reading, over } = badge
    this.off = state === 'off'
    const text: Key =
      state === 'off' ? (reason === 'disconnected' ? 'badge_disconnected' : 'badge_off') : reading === 'reading' ? (state === 'on' ? 'badge_on' : 'badge_not_saved') : `badge_${reading.replace('-', '_') as 'captions_off' | 'no_captions' | 'no_names'}`
    this.mark.style.setProperty('background', COLORS[state], 'important')
    if (this.label.textContent !== this.t(text)) this.label.textContent = this.t(text)
    this.captions.style.setProperty('display', !this.off && reading === 'captions-off' ? 'inline-block' : 'none', 'important')
    this.toggle.style.setProperty('display', reason === 'disconnected' || over ? 'none' : 'inline-block', 'important')
    this.toggle.textContent = this.t(this.off ? 'badge_turn_on' : 'badge_turn_off')
    if (this.host.parentNode !== doc.documentElement) doc.documentElement.append(this.host)
  }
}
