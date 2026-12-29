import type { CallReply } from '../core/calls.ts'
import type { PageMessage } from '../background/messages.ts'
import { siteOf } from '../sites/registry.ts'
import { Recorder } from './recorder.ts'

const READ_MS = 200
const LOADED = Symbol.for('eclume.page')
const scope = globalThis as unknown as Record<symbol, (() => boolean) | undefined>

function run(): void {
  const site = siteOf(location.origin)
  if (!site || window.top !== window || scope[LOADED]?.()) return
  // An updated extension runs its page script again beside the old one, which can no longer send.
  scope[LOADED] = () => chrome.runtime?.id !== undefined

  const send = async (message: PageMessage): Promise<CallReply> => {
    const reply = (await chrome.runtime.sendMessage(message)) as CallReply | { error: string } | undefined
    if (!reply || 'error' in reply) throw new Error('eclume: not stored')
    return reply
  }
  const recorder = new Recorder({ doc: document, adapter: site.adapter, send })

  let waiting: ReturnType<typeof setTimeout> | null = null
  const read = () => {
    waiting = null
    // The extension was updated, reloaded or removed: a new copy takes over.
    if (!chrome.runtime?.id) return stop()
    recorder.tick()
  }
  const observer = new MutationObserver(() => {
    waiting ??= setTimeout(read, READ_MS)
  })
  const timer = setInterval(read, 1_000)
  const closing = () => recorder.close()
  const pressed = (event: Event) => {
    if (event.isTrusted && event.target instanceof Element) recorder.press(event.target)
  }
  const stop = () => {
    removeEventListener('click', pressed, true)
    observer.disconnect()
    clearInterval(timer)
    removeEventListener('pagehide', closing)
  }
  observer.observe(document, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ['id', 'data-tid'] })
  addEventListener('pagehide', closing)
  // Before the page's own handlers, which take the control away.
  addEventListener('click', pressed, true)
  chrome.runtime.onMessage.addListener((message: unknown) => {
    if ((message as { type?: unknown } | null)?.type === 'nudge') recorder.nudge()
  })
  read()
}

run()
