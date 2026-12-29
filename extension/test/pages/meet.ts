import type { SyntheticCaption, SyntheticPage } from './page.ts'

interface Said {
  name: string
  text: string
}

/** Google Meet on the web: the bottom bar with its icon buttons and the caption region. */
export class MeetPage implements SyntheticPage {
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

  private icon(name: string): HTMLElement {
    return this.node('i', { class: 'google-symbols', 'aria-hidden': 'true' }, name)
  }

  private prejoin(): void {
    this.doc.title = 'Meet'
    this.doc.body.replaceChildren(this.node('div', { id: 'app' }, this.node('button', {}, this.node('span', {}, 'Join now'))))
  }

  join(title: string, { captions = false } = {}): void {
    this.said = []
    this.on = false
    this.title = title
    this.doc.title = `Meet – ${title}`
    const leave = this.node('button', { 'aria-label': 'Leave call', jsname: 'CQylAd' }, this.icon('call_end'))
    leave.addEventListener('click', () => this.leave())
    const toggle = this.node('button', { id: 'captions', 'aria-label': 'Turn on captions', 'aria-pressed': 'false' }, this.icon('closed_caption_off'))
    toggle.addEventListener('click', () => this.setCaptions(!this.on))
    this.doc.body.replaceChildren(
      this.node('div', { id: 'app' },
        this.node('div', { id: 'stage' }, this.node('div', { 'data-self-name': 'Robin Own' }, this.node('span', {}, 'Robin Own'))),
        this.node('div', { id: 'bar' },
          this.node('div', { id: 'name', 'data-meeting-title': title }, title),
          toggle, leave)))
    if (captions) this.setCaptions(true)
  }

  leave(): void {
    this.on = false
    this.prejoin()
  }

  leaveControl(): Element {
    return this.doc.querySelector('[jsname="CQylAd"] i') as Element
  }

  loseControls(): void {
    this.parked = this.doc.getElementById('bar')
    this.parked?.remove()
  }

  findControls(): void {
    if (this.parked) this.doc.getElementById('app')?.append(this.parked)
  }

  rename(title: string): void {
    this.title = title
    const name = this.doc.getElementById('name')
    name?.setAttribute('data-meeting-title', title)
    if (name) name.textContent = title
    this.doc.title = `(2) Meet – ${title}`
  }

  setCaptions(on: boolean): void {
    this.on = on
    const toggle = this.doc.getElementById('captions')
    toggle?.setAttribute('aria-pressed', String(on))
    toggle?.setAttribute('aria-label', on ? 'Turn off captions' : 'Turn on captions')
    toggle?.replaceChildren(this.icon(on ? 'closed_caption' : 'closed_caption_off'))
    this.doc.querySelector('[role="region"]')?.remove()
    if (!on) return
    this.said = []
    this.doc.getElementById('stage')?.append(
      this.node('div', { role: 'region', tabindex: '0', 'aria-label': 'Captions' },
        this.node('div', { id: 'rows' }),
        this.node('button', {}, this.icon('arrow_downward'), this.node('span', {}, 'Jump to bottom'))))
  }

  captionsOn(): boolean {
    return this.on
  }

  private get list(): Element {
    const list = this.doc.getElementById('rows')
    if (!list) throw new Error('captions are off')
    return list
  }

  private draw(said: Said): HTMLElement {
    return this.node('div', { class: 'nMcdL' },
      this.node('div', {}, this.node('img', { alt: '' }), this.node('span', { class: 'NWpY1d' }, said.name)),
      this.node('div', { class: 'ygicle' }, said.text))
  }

  say(name: string, text: string): SyntheticCaption {
    const said = { name, text }
    this.said.push(said)
    this.list.append(this.draw(said))
    const element = () => this.list.children[this.said.indexOf(said)]
    return {
      becomes: (next) => {
        said.text = next
        const node = element()?.querySelector('.ygicle')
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

  /** A side panel covers the bar's name and takes the tab's name. */
  lookElsewhere(title: string): void {
    this.doc.getElementById('name')?.remove()
    this.doc.title = title
  }

  lookBack(): void {
    this.doc.getElementById('bar')?.prepend(this.node('div', { id: 'name', 'data-meeting-title': this.title }, this.title))
    this.doc.title = `Meet – ${this.title}`
  }
}
