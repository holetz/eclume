import type { Adapter, Site } from './adapter.ts'

// Everything the extension knows about the Teams page is in MARKS. Each list goes from the most
// trusted marker to the oldest; the element ids and `data-tid` do not change with the language.
export const MARKS = {
  hangUp: ['#hangup-button', '[data-tid="hangup-main-btn"]', '[data-tid="hangup-leave-button"]', '[data-tid="hangup-end-meeting-button"]', '[data-tid="hangup-button"]', '[data-tid="anon-hangup-button"]', '[data-tid="call-hangup"]'],
  lobby: ['[data-tid="lobby-screen"]', '[data-tid="lobby-waiting-screen"]', '[data-tid="prejoin-join-button"]'],
  more: ['#callingButtons-showMoreBtn', '[data-tid="more-button"]'],
  captionsButton: ['#closed-captions-button', '[data-tid^="closed-captions-button"]'],
  languageMenu: ['#LanguageSpeechMenuControl-id'],
  captionsBox: ['[data-tid="closed-caption-renderer-wrapper"]', '[data-tid="closed-caption-v2-window-wrapper"]', '[data-tid="closed-caption-v2-virtual-list-content"]', '[data-tid="closed-captions-renderer"]'],
  author: '[data-tid="author"]',
  text: '[data-tid="closed-caption-text"]',
}

/**
 * The section Teams names before the title of a call opened from the calendar. Only these: after any other, such
 * as a chat, comes the name of a person or a group.
 */
const CALENDAR = ['Calendar', 'Calendário', 'Calendario', 'Calendrier']

const MENU_WAIT_MS = 3_000

function find(doc: Document, marks: string[]): HTMLElement | null {
  for (const mark of marks) {
    const element = doc.querySelector<HTMLElement>(mark)
    if (element) return element
  }
  return null
}

/** The element that holds one caption: the largest one around the text with no other caption in it. */
function captionOf(text: Element, box: Element): Element {
  let element = text
  while (element.parentElement && element.parentElement !== box && element.parentElement.querySelectorAll(MARKS.text).length === 1) {
    element = element.parentElement
  }
  return element
}

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

async function appears(doc: Document, marks: string[]): Promise<HTMLElement | null> {
  for (let waited = 0; ; waited += 100) {
    const element = find(doc, marks)
    if (element || waited >= MENU_WAIT_MS) return element
    await wait(100)
  }
}

function pressed(button: HTMLElement): boolean {
  return (button.dataset['tid'] ?? '').endsWith('-on') || button.ariaChecked === 'true' || button.ariaPressed === 'true' ||
    button.getAttribute('aria-checked') === 'true' || button.getAttribute('aria-pressed') === 'true'
}

const adapter: Adapter = {
  inCall: (doc) => find(doc, MARKS.hangUp) !== null && find(doc, MARKS.lobby) === null,

  outside: (doc) => find(doc, MARKS.lobby) !== null,

  leaves: (pressed) => pressed.closest(MARKS.hangUp.join(',')) !== null,

  title(doc) {
    // The tab's title is the meeting's only while the call fills the page. With the call minimized it
    // names a chat or another section, and the calling toolbar is gone.
    if (!find(doc, MARKS.more)) return null
    const parts = doc.title.replace(/^\(\d+\+?\)\s*/, '').split('|').map((part) => part.trim())
    if (parts.pop() !== 'Microsoft Teams') return null
    const [first = '', second, ...rest] = parts
    if (rest.length > 0) return null
    if (CALENDAR.includes(first)) return second || null
    return second === undefined ? first || null : null
  },

  captions(doc) {
    const box = find(doc, MARKS.captionsBox)
    const root = box ?? doc.body
    const texts = Array.from(root.querySelectorAll(MARKS.text))
    const entries = texts.map((text) => {
      const node = captionOf(text, root)
      return { node, name: node.querySelector(MARKS.author)?.textContent ?? '', text: text.textContent ?? '' }
    })
    return { on: box !== null || entries.length > 0, entries }
  },

  async turnCaptionsOn(doc, wanted) {
    const off = () => wanted() && !adapter.captions(doc).on
    let button = find(doc, MARKS.captionsButton)
    let menu: HTMLElement | null = null
    if (!button) {
      menu = await appears(doc, MARKS.more)
      if (!menu || !off()) return
      if (menu.getAttribute('aria-expanded') !== 'true') menu.click()
      const item = await appears(doc, [...MARKS.captionsButton, ...MARKS.languageMenu])
      if (item?.matches(MARKS.languageMenu.join(','))) item.click()
      button = item && (await appears(doc, MARKS.captionsButton))
    }
    if (button && !pressed(button) && off()) button.click()
    await wait(100)
    if (menu?.getAttribute('aria-expanded') === 'true') menu.click()
  },
}

export const teams: Site = {
  id: 'teams',
  name: 'Microsoft Teams',
  platform: 'teams',
  origins: ['https://teams.microsoft.com/*', 'https://teams.cloud.microsoft/*', 'https://teams.live.com/*'],
  adapter,
}
