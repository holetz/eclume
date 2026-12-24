import { JSDOM } from 'jsdom'
import { describe, expect, test, vi } from 'vitest'
import { meet } from '../../src/sites/meet.ts'
import { Harness } from '../harness.ts'

// What only the Meet page has; what every site must do is in behaviour.ts.
const { adapter } = meet
const page = (body: string, title = 'Meet – Weekly') => new JSDOM(`<!doctype html><title>${title}</title><body>${body}</body>`).window.document
const icon = (name: string) => `<i class="google-symbols">${name}</i>`
const LEAVE = `<button>${icon('call_end')}</button>`
const row = (name: string, text: string) => `<div><div><img alt=""><span class="NWpY1d">${name}</span></div><div class="ygicle">${text}</div></div>`
const region = (inside: string, label = 'Captions') => `<div role="region" tabindex="0" aria-label="${label}">${inside}</div>`
const said = (doc: Document) => adapter.captions(doc).entries.map((entry) => `${entry.name}: ${entry.text}`)

test('a call is a leave button, by its icon in any language or by its marker', () => {
  for (const button of [LEAVE, '<button jsname="CQylAd"></button>', '<button aria-label="Leave call"></button>', '<button aria-label="Sair da chamada"></button>']) {
    expect(adapter.inCall(page(button))).toBe(true)
    expect(adapter.outside(page(button))).toBe(false)
  }
  expect(adapter.inCall(page('<i>call_end</i>'))).toBe(false)
})

test('the join screen and the screen after a call are outside for certain', () => {
  for (const text of ['Join now', 'Ask to join', 'Rejoin', 'Return to home screen', 'Participar agora']) expect(adapter.outside(page(`<button><span>${text}</span></button>`))).toBe(true)
  expect(adapter.outside(page('<button jsname="Qx7uuf"></button>'))).toBe(true)
  expect(adapter.outside(page('<button>More options</button>'))).toBe(false)
  // A prompt in the call that offers to join something is not the end of the call.
  expect(adapter.outside(page(`${LEAVE}<button>Join now</button>`))).toBe(false)
})

test.each([
  ['<div data-meeting-title="Planning"></div>', 'Meet – abc-defg-hij', 'Planning'],
  ['<div class="u6vdEc">abc-defg-hij</div>', 'Meet', 'abc-defg-hij'],
  ['', 'Meet – Weekly', 'Weekly'],
  ['', '(2) Meet - abc-defg-hij', 'abc-defg-hij'],
  ['', 'Meet', null],
  ['', 'Chat | Sam Sample', null],
])('title from %s on a tab named %s', (body, tab, title) => {
  expect(adapter.title(page(body, tab))).toBe(title)
})

test('captions are read by name and text, without the button of the box', () => {
  const doc = page(region(`<div>${row('Alex Example', 'Hello.')}${row('Sam Sample', 'Hi.')}</div><button>${icon('arrow_downward')}<span>Jump to bottom</span></button>`))
  expect(said(doc)).toEqual(['Alex Example: Hello.', 'Sam Sample: Hi.'])
})

test('when the class names change, a caption is a block with a picture, a name and a text', () => {
  const block = (name: string, text: string) => `<div><div><img alt=""><span>${name}</span></div><div>${text}</div></div>`
  const doc = page(region(`${block('Alex Example', 'Hello.')}${block('Sam Sample', 'Hi.')}<button><img alt=""><span>Jump</span><div>to bottom</div></button>`, 'Legendas'))
  expect(said(doc)).toEqual(['Alex Example: Hello.', 'Sam Sample: Hi.'])
})

test('a box in another language counts once it has a caption, and another focusable region never', () => {
  expect(adapter.captions(page(region('<p>Notes</p>', 'Notizen'))).on).toBe(false)
  expect(adapter.captions(page(region(row('Alex Example', 'Hallo.'), 'Untertitel'))).on).toBe(true)
  expect(adapter.captions(page(`<button aria-pressed="true">${icon('closed_caption')}</button>`)).on).toBe(true)
  expect(adapter.captions(page(region(''))).on).toBe(true)
})

test.each(['You', 'Você', 'Tú', 'Vous'])('the person Meet calls %s goes by the name the page holds, never by that word', (you) => {
  const rows = region(row(you, 'My own words.'))
  expect(said(page(`<div data-self-name="Robin Own"></div>${rows}`))).toEqual(['Robin Own: My own words.'])
  expect(said(page(`<div data-self-name="${you}"></div>${rows}`))).toEqual([': My own words.'])
  expect(said(page(rows))).toEqual([': My own words.'])
})

test('captions behind the menu are found, and the menu is left closed', async () => {
  const doc = page(`${LEAVE}<button id="menu" aria-expanded="false">${icon('translate_cc')}</button>`)
  const menu = doc.getElementById('menu') as HTMLElement
  const press = vi.fn()
  menu.addEventListener('click', () => {
    const open = menu.getAttribute('aria-expanded') !== 'true'
    menu.setAttribute('aria-expanded', String(open))
    if (!open) return
    const item = doc.createElement('button')
    item.setAttribute('aria-label', 'Turn on captions')
    item.addEventListener('click', press)
    doc.body.append(item)
  })
  await adapter.turnCaptionsOn(doc, () => true)
  expect(press).toHaveBeenCalledTimes(1)
  expect(menu.getAttribute('aria-expanded')).toBe('false')
})

test('a button that is pressed or says turn off is never pressed', async () => {
  for (const attributes of ['aria-pressed="true"', 'aria-label="Turn off captions"', 'aria-label="Desativar legendas"']) {
    const doc = page(`${LEAVE}<button id="b" ${attributes}>${icon('closed_caption_off')}</button>`)
    const press = vi.fn()
    doc.getElementById('b')?.addEventListener('click', press)
    await adapter.turnCaptionsOn(doc, () => true)
    expect(press).not.toHaveBeenCalled()
  }
}, 20_000)

test('nothing is pressed once the person changed their mind', async () => {
  const doc = page(`${LEAVE}<button id="b">${icon('closed_caption_off')}</button>`)
  const press = vi.fn()
  doc.getElementById('b')?.addEventListener('click', press)
  await adapter.turnCaptionsOn(doc, () => false)
  expect(press).not.toHaveBeenCalled()
})

describe('a block that starts over', () => {
  const FIRST = 'We start with the schedule of the next weeks and the people who are going to be away during them, one team after another, and then the rooms.'
  const NEXT = 'So the next one is the budget.'

  async function call() {
    const h = await Harness.ready({ site: meet })
    const tab = h.open()
    tab.page.join('Weekly', { captions: true })
    const caption = tab.page.say('Alex Example', FIRST)
    await h.wait(3_000)
    return { h, tab, caption }
  }

  test('loses nothing and repeats nothing', async () => {
    const { h, tab, caption } = await call()
    caption.becomes(NEXT)
    await h.wait()
    caption.becomes(`${NEXT} It is short.`)
    await h.wait()
    await h.leave(tab)
    expect(h.sent()).toEqual([`Alex Example: ${FIRST} ${NEXT} It is short.`])
  })

  test('that only drops its oldest words does not repeat the ones it keeps', async () => {
    const { h, tab, caption } = await call()
    const long = `${FIRST} ${FIRST}`
    caption.becomes(long)
    await h.wait()
    caption.becomes(`${long.slice(-60)} The end.`)
    await h.wait()
    await h.leave(tab)
    expect(h.sent()).toEqual([`Alex Example: ${long} The end.`])
  })

  test('what was said while it was off stays out of a block that goes on', async () => {
    const { h, tab, caption } = await call()
    await tab.recorder.turn(true)
    caption.becomes(`${FIRST} Said while it was off.`)
    await h.wait(3_000)
    await tab.recorder.turn(false)
    await h.wait(3_000)
    await h.leave(tab)
    expect(h.sent()).toEqual([`Alex Example: ${FIRST}`])
  })

  test('a block that started over while the call was off brings nothing of that time', async () => {
    const { h, tab, caption } = await call()
    await tab.recorder.turn(true)
    caption.becomes('Said while it was off.')
    await h.wait(3_000)
    await tab.recorder.turn(false)
    await h.wait(3_000)
    await h.leave(tab)
    expect(h.sent()).toEqual([`Alex Example: ${FIRST}`])
  })

  test('deleted words do not come back with a block that started over', async () => {
    const { h, tab, caption } = await call()
    caption.becomes(NEXT)
    await h.wait(3_000)
    const id = (await h.state(tab)).call?.id as string
    await h.ui({ type: 'ui/call', call: id, action: 'erase' })
    await h.wait(3_000)
    caption.becomes(`${NEXT} Grown after the deletion.`)
    await h.wait(3_000)
    tab.page.say('Sam Sample', 'After it.')
    await h.wait(3_000)
    await h.leave(tab)
    expect(h.sent()).toEqual(['Sam Sample: After it.'])
  })
})
