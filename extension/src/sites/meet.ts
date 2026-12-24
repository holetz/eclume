import type { CaptionEntry } from '../core/model.ts'
import type { Adapter, Site } from './adapter.ts'

// Everything the extension knows about the Meet page is here. Meet generates its class names, so the icon
// ligatures and the roles come first. Where each marker comes from:
// docs/standards/code/browser-extension.md §Google Meet. None was proven on a call of ours.
export const MARKS = {
  icons: 'i, .google-symbols, .google-material-icons',
  leaveIcon: 'call_end',
  leave: ['button[jsname="CQylAd"]', 'button[aria-label="Leave call"]', 'button[aria-label="Sair da chamada"]'],
  /** The join screen and the screen after a call. */
  outsideButton: 'button[jsname="Qx7uuf"]',
  outsideTexts: ['Join now', 'Ask to join', 'Rejoin', 'Return to home screen', 'Participar agora', 'Pedir para participar', 'Participar novamente', 'Voltar à tela inicial'],
  title: ['[data-meeting-title]', '.u6vdEc'],
  tabName: /^(?:\(\d+\+?\)\s*)?Meet\s+[-–—]\s+(.+)$/,
  captionsBox: ['[role="region"][aria-label="Captions"]', '[role="region"][aria-label="Legendas"]'],
  /** A box labelled in another language: it counts only with a caption in it. */
  focusBox: '[role="region"][tabindex="0"]',
  author: '.NWpY1d',
  text: '.ygicle',
  captionsOffIcon: 'closed_caption_off',
  captionsOnIcon: 'closed_caption',
  captionsMenuIcon: 'translate_cc',
  turnOn: /turn on captions|ativar legendas/i,
  turnOff: /turn off captions|desativar legendas/i,
  self: '[data-self-name]',
  /** How Meet names the person's own captions, in English, Portuguese, Spanish and French. */
  you: ['You', 'Você', 'Tú', 'Vous'],
}

const MENU_WAIT_MS = 3_000
/** A block this much shorter than before started over; a correction of the recognizer is far smaller. */
const RESTART_CHARACTERS = 100
const OVERLAP_CHARACTERS = 10

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

function textOf(element: Element | null | undefined): string {
  return element?.textContent?.trim() ?? ''
}

function buttons(doc: Document): HTMLButtonElement[] {
  return Array.from(doc.querySelectorAll('button'))
}

function hasIcon(button: Element, name: string): boolean {
  return Array.from(button.querySelectorAll(MARKS.icons)).some((icon) => textOf(icon) === name)
}

function leaveButton(doc: Document): Element | undefined {
  return buttons(doc).find((b) => hasIcon(b, MARKS.leaveIcon)) ?? MARKS.leave.map((mark) => doc.querySelector(mark)).find((b) => b !== null)
}

function pressed(button: Element): boolean {
  return button.getAttribute('aria-pressed') === 'true' || button.getAttribute('aria-checked') === 'true'
}

function label(button: Element): string {
  return button.getAttribute('aria-label') ?? ''
}

/** The control that turns captions on, never one that would turn them off. */
function turnOnButton(doc: Document): HTMLButtonElement | undefined {
  return buttons(doc).find((b) => (hasIcon(b, MARKS.captionsOffIcon) || MARKS.turnOn.test(label(b))) && !pressed(b) && !MARKS.turnOff.test(label(b)))
}

function captionsPressed(doc: Document): boolean {
  return buttons(doc).some((b) => pressed(b) && (hasIcon(b, MARKS.captionsOnIcon) || hasIcon(b, MARKS.captionsOffIcon)))
}

function box(doc: Document): Element | null {
  for (const mark of MARKS.captionsBox) {
    const found = doc.querySelector(mark)
    if (found) return found
  }
  return Array.from(doc.querySelectorAll(MARKS.focusBox)).find((region) => region.querySelector(MARKS.author)) ?? null
}

/** The last block of text of a caption: not a button's, and not the one that holds the name. */
function textBlock(row: Element, name: Element): Element | undefined {
  return Array.from(row.querySelectorAll('div'))
    .filter((div) => !div.contains(name) && !div.closest('button') && !div.querySelector('div, img') && textOf(div) !== '')
    .at(-1)
}

interface Row {
  node: Element
  name: string
  text: string
}

function rows(root: Element): Row[] {
  const authors = Array.from(root.querySelectorAll(MARKS.author))
  if (authors.length > 0) {
    return authors.map((author) => {
      let node: Element = author
      while (node.parentElement && node.parentElement !== root && node.parentElement.querySelectorAll(MARKS.author).length === 1) node = node.parentElement
      const text = node.querySelector(MARKS.text) ?? textBlock(node, author)
      return { node, name: textOf(author), text: textOf(text) }
    })
  }
  // The class names changed: a caption is a block with a picture, a name and a text.
  const found = new Map<Element, Row>()
  for (const picture of Array.from(root.querySelectorAll('img'))) {
    for (let node = picture.parentElement; node && node !== root; node = node.parentElement) {
      if (node.querySelectorAll('img').length > 1) break
      const name = Array.from(node.querySelectorAll('span')).find((span) => !span.closest('button') && textOf(span) !== '')
      const text = name && textBlock(node, name)
      if (!name || !text) continue
      found.set(node, { node, name: textOf(name), text: textOf(text) })
      break
    }
  }
  return [...found.values()]
}

/** The person's own name, as the page holds it for their picture, or ''. */
function selfName(doc: Document): string {
  for (const element of Array.from(doc.querySelectorAll(MARKS.self))) {
    const name = element.getAttribute('data-self-name')?.trim() ?? ''
    if (name && !MARKS.you.includes(name)) return name
  }
  return ''
}

interface Seen {
  name: string
  /** What left the block when it started over. */
  before: string
  shown: string
}

// The one thing this adapter remembers: Meet empties a block that grew long, and without what was there
// the short new text would read as a correction of the long one.
const blocks = new WeakMap<Element, Seen>()

/** How many characters at the end of `previous` are still at the start of `next`. */
function overlap(previous: string, next: string): number {
  for (let size = Math.min(previous.length, next.length); size >= OVERLAP_CHARACTERS; size -= 1) {
    if (previous.endsWith(next.slice(0, size))) return size
  }
  return 0
}

/** Everything that was said in a block, what left it included. */
function whole({ node, name, text }: Row): string {
  const seen = blocks.get(node)
  if (!text) return ''
  let before = seen?.name === name ? seen.before : ''
  if (seen?.name === name && text.length < seen.shown.length - RESTART_CHARACTERS) {
    const kept = overlap(seen.shown, text)
    before += kept > 0 ? seen.shown.slice(0, -kept) : `${seen.shown} `
  }
  blocks.set(node, { name, before, shown: text })
  return before + text
}

async function appears(find: () => HTMLButtonElement | undefined): Promise<HTMLButtonElement | undefined> {
  for (let waited = 0; ; waited += 100) {
    const element = find()
    if (element || waited >= MENU_WAIT_MS) return element
    await wait(100)
  }
}

const adapter: Adapter = {
  inCall: (doc) => leaveButton(doc) !== undefined,

  outside: (doc) =>
    !leaveButton(doc) && (doc.querySelector(MARKS.outsideButton) !== null || buttons(doc).some((b) => MARKS.outsideTexts.includes(textOf(b)))),

  title(doc) {
    for (const mark of MARKS.title) {
      const element = doc.querySelector(mark)
      const title = element?.getAttribute('data-meeting-title')?.trim() || textOf(element)
      if (title) return title
    }
    // The tab's name, only in the form Meet gives it in a call. A meeting with no title shows its code.
    return MARKS.tabName.exec(doc.title)?.[1]?.trim() || null
  },

  captions(doc) {
    const root = box(doc)
    const you = root ? selfName(doc) : ''
    const entries: CaptionEntry[] = (root ? rows(root) : []).map((row) => {
      const name = MARKS.you.includes(row.name) ? you : row.name
      return { node: row.node, name, text: whole(row) }
    })
    return { on: root !== null || captionsPressed(doc), entries }
  },

  async turnCaptionsOn(doc, wanted) {
    const off = () => wanted() && !adapter.captions(doc).on
    if (!off()) return
    let button = turnOnButton(doc)
    let menu: HTMLButtonElement | undefined
    if (!button) {
      menu = await appears(() => buttons(doc).find((b) => hasIcon(b, MARKS.captionsMenuIcon)))
      if (!menu || !off()) return
      if (menu.getAttribute('aria-expanded') !== 'true') menu.click()
      button = await appears(() => turnOnButton(doc))
    }
    if (button && off()) button.click()
    await wait(100)
    if (menu?.getAttribute('aria-expanded') === 'true') menu.click()
  },
}

export const meet: Site = {
  id: 'meet',
  name: 'Google Meet',
  platform: 'meet',
  origins: ['https://meet.google.com/*'],
  adapter,
}
