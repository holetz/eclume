import type { CallReply } from '../core/calls.ts'
import type { PageMessage } from '../background/messages.ts'
import { siteOf } from '../sites/registry.ts'
import { t } from '../ui/text.ts'
import { PageBadge } from './badge.ts'
import { type Badge, Recorder } from './recorder.ts'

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
  let badge: PageBadge | null = null
  let shown: Badge | null = null
  const show = (next: Badge | null) => {
    shown = next
    badge ??= new PageBadge(document, t, { turn: (off) => void recorder.turn(off), captions: () => void recorder.turnCaptionsOn() })
    badge.show(document, next)
  }
  const recorder = new Recorder({ doc: document, adapter: site.adapter, send, show })

  let waiting: ReturnType<typeof setTimeout> | null = null
  const read = () => {
    waiting = null
    // The extension was updated, reloaded or removed: a new copy takes over, this one leaves no trace.
    if (!chrome.runtime?.id) return stop()
    recorder.tick()
    // The page may have removed it.
    if (shown) badge?.show(document, shown)
  }
  const observer = new MutationObserver(() => {
    waiting ??= setTimeout(read, READ_MS)
  })
  const timer = setInterval(read, 1_000)
  const closing = () => recorder.close()
  const stop = () => {
    observer.disconnect()
    clearInterval(timer)
    removeEventListener('pagehide', closing)
    badge?.show(document, null)
  }
  observer.observe(document, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ['id', 'data-tid'] })
  addEventListener('pagehide', closing)
  chrome.runtime.onMessage.addListener((message: unknown) => {
    if ((message as { type?: unknown } | null)?.type === 'nudge') recorder.nudge()
  })
  read()
}

run()
