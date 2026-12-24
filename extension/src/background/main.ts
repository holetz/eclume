import { Database } from '../core/db.ts'
import { ALARM, browser } from './chrome.ts'
import { type Sender, from, pageMessage, uiMessage } from './messages.ts'
import { Service } from './service.ts'

const service = new Service({
  db: new Database(),
  browser,
  fetch: (url, init) => fetch(url, init),
  // Any call to the browser restarts the 30 s after which an idle worker is stopped.
  beat: () => void chrome.runtime.getPlatformInfo(),
})
const self = { id: chrome.runtime.id, origin: new URL(chrome.runtime.getURL('')).origin }
const report = (error: unknown) => console.error('eclume:', error)

chrome.runtime.onMessage.addListener((message: unknown, sender, respond) => {
  const who = from(sender as Sender, self)
  const answer = async () => {
    if (who?.kind === 'page') {
      const parsed = pageMessage(message)
      if (parsed) return service.page(parsed, who)
    } else if (who?.kind === 'ui') {
      const parsed = uiMessage(message)
      if (parsed) return service.ui(parsed)
    }
    return { error: 'refused' }
  }
  answer().then(respond, (error: unknown) => {
    report(error)
    respond({ error: 'failed' })
  })
  return true
})

// Everything in memory is gone each time the browser stops the worker, so each of these starts from the disk.
const tick = () => service.tick().then(() => service.idle()).catch(report)
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === ALARM) void tick()
})
// The last message of the page may arrive after the tab is gone.
chrome.tabs.onRemoved.addListener(() => void setTimeout(tick, 1_000))
chrome.runtime.onStartup.addListener(() => void service.applySites().then(tick).catch(report))
chrome.runtime.onInstalled.addListener(({ reason }) => {
  void service.applySites().then(tick).catch(report)
  if (reason === 'install') void chrome.runtime.openOptionsPage()
})
// Installed by the desktop app: with a worker running, the browser holds a new version back until its next start.
chrome.runtime.onUpdateAvailable.addListener(() => {
  service.free().then((free) => free && chrome.runtime.reload(), report)
})
chrome.permissions.onAdded.addListener(() => void service.applySites().catch(report))
chrome.permissions.onRemoved.addListener(() => void service.applySites().catch(report))
