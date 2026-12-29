import type { SyntheticCaption, SyntheticPage } from './page.ts'

interface Said {
  name: string
  text: string
}

/** Teams on the web, 2026 layout: the calling toolbar, the More menu and the caption list. */
export class TeamsPage implements SyntheticPage {
  private readonly doc: Document
  private said: Said[] = []
  private title = ''
  private on = false
  private parked: HTMLElement | null = null

  constructor(doc: Document) {
    this.doc = doc
    this.prejoin()
  }

  private node(tag: string, attributes: Record<string, string>, ...children: (Node | string)[]): HTMLElement {
    const element = this.doc.createElement(tag)
    for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value)
    element.append(...children)
    return element
  }

  private prejoin(): void {
    this.doc.title = 'Calendar | Microsoft Teams'
    this.doc.body.replaceChildren(this.node('div', { id: 'app' }, this.node('button', { 'data-tid': 'prejoin-join-button' }, 'Join now')))
  }

  join(title: string, { captions = false } = {}): void {
    this.said = []
    this.on = false
    this.title = title
    this.doc.title = `Calendar | ${title} | Microsoft Teams`
    const more = this.node('button', { id: 'callingButtons-showMoreBtn', 'data-tid': 'more-button', 'aria-expanded': 'false' }, 'More')
    more.addEventListener('click', () => this.toggleMenu(more))
    this.doc.body.replaceChildren(
      this.node('div', { id: 'app' },
        this.node('div', { id: 'toolbar' }, more, this.node('button', { id: 'hangup-button', 'data-tid': 'hangup-main-btn' }, 'Leave')),
        this.node('div', { id: 'stage' })))
    this.doc.getElementById('hangup-button')?.addEventListener('click', () => this.leave())
    if (captions) this.setCaptions(true)
  }

  private toggleMenu(more: HTMLElement): void {
    const menu = this.doc.getElementById('more-menu')
    more.setAttribute('aria-expanded', String(!menu))
    if (menu) return menu.remove()
    const item = this.node('div', { id: 'closed-captions-button', role: 'menuitemcheckbox', 'data-tid': `closed-captions-button-${this.on ? 'on' : 'off'}`, 'aria-checked': String(this.on) }, 'Captions')
    item.addEventListener('click', () => {
      this.setCaptions(!this.on)
      this.toggleMenu(more)
    })
    this.doc.body.append(this.node('div', { id: 'more-menu', role: 'menu' }, item))
  }

  leave(): void {
    this.on = false
    this.prejoin()
  }

  leaveControl(): Element {
    return this.doc.getElementById('hangup-button') as Element
  }

  loseControls(): void {
    this.parked = this.doc.getElementById('toolbar')
    this.parked?.remove()
  }

  findControls(): void {
    if (this.parked) this.doc.getElementById('app')?.prepend(this.parked)
  }

  rename(title: string): void {
    this.title = title
    this.doc.title = `(2) Calendar | ${title} | Microsoft Teams`
  }

  setCaptions(on: boolean): void {
    this.on = on
    this.doc.querySelector('[data-tid="closed-caption-renderer-wrapper"]')?.remove()
    if (!on) return
    this.said = []
    this.doc.getElementById('stage')?.append(
      this.node('div', { 'data-tid': 'closed-caption-renderer-wrapper' },
        this.node('div', { 'data-tid': 'closed-caption-v2-window-wrapper' },
          this.node('button', {}, 'Caption settings'),
          this.node('div', { 'data-tid': 'closed-caption-v2-virtual-list-content' }))))
  }

  captionsOn(): boolean {
    return this.on
  }

  private get list(): Element {
    const list = this.doc.querySelector('[data-tid="closed-caption-v2-virtual-list-content"]')
    if (!list) throw new Error('captions are off')
    return list
  }

  private draw(said: Said): HTMLElement {
    return this.node('div', { class: 'fui-ChatMessageCompact' },
      this.node('div', {}, this.node('span', { 'data-tid': 'author' }, said.name)),
      this.node('div', {}, this.node('span', { 'data-tid': 'closed-caption-text' }, said.text)))
  }

  say(name: string, text: string): SyntheticCaption {
    const said = { name, text }
    this.said.push(said)
    this.list.append(this.draw(said))
    const element = () => this.list.children[this.said.indexOf(said)]
    return {
      becomes: (next) => {
        said.text = next
        const node = element()?.querySelector('[data-tid="closed-caption-text"]')
        if (node) node.textContent = next
      },
      remove: () => {
        element()?.remove()
        this.said.splice(this.said.indexOf(said), 1)
      },
    }
  }

  redraw(): void {
    this.list.replaceChildren(...this.said.map((said) => this.draw(said)))
  }

  /** The call becomes a small window: it can be left from there, but the calling toolbar is gone. */
  lookElsewhere(title: string): void {
    this.doc.getElementById('callingButtons-showMoreBtn')?.setAttribute('hidden', '')
    this.doc.getElementById('callingButtons-showMoreBtn')?.removeAttribute('data-tid')
    this.doc.getElementById('callingButtons-showMoreBtn')?.setAttribute('id', 'parked')
    this.doc.title = `(3) Chat | ${title} | Microsoft Teams`
  }

  lookBack(): void {
    const more = this.doc.getElementById('parked')
    more?.removeAttribute('hidden')
    more?.setAttribute('id', 'callingButtons-showMoreBtn')
    this.doc.title = `Calendar | ${this.title} | Microsoft Teams`
  }
}
