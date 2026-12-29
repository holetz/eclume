import { SITES } from '../sites/registry.ts'
import type { Site } from '../sites/adapter.ts'
import { t } from '../ui/text.ts'
import type { Browser, Icon } from './service.ts'

export const ALARM = 'eclume'
/** The name the desktop app registers in the browsers: desktop/src-tauri/src/page_calls.rs. */
const APP = 'io.github.holetz.eclume'
const PAGE_SCRIPT = 'page.js'
const BADGES: Record<Icon, { text: string; color: string }> = {
  on: { text: 'ON', color: '#56663a' },
  off: { text: 'OFF', color: '#625b52' },
  problem: { text: '!', color: '#b8432c' },
  waiting: { text: '', color: '#625b52' },
}

const quiet = () => undefined

async function show(icon: Icon, tabId?: number): Promise<void> {
  const where = tabId === undefined ? {} : { tabId }
  await chrome.action.setBadgeBackgroundColor({ color: BADGES[icon].color, ...where })
  await chrome.action.setBadgeTextColor({ color: '#ffffff', ...where })
  await chrome.action.setBadgeText({ text: BADGES[icon].text, ...where })
  await chrome.action.setTitle({ title: t(`icon_${icon}`), ...where })
}

/**
 * The icon of each tab that may have one of its own, so none stays "on" after its call. A worker that just
 * started does not know which do, so it begins with every open tab.
 */
let shown: Map<number, Icon | null> | null = null

export const browser: Browser = {
  allowed: (origins) => chrome.permissions.contains({ origins }),
  release: async (origin) => void (await chrome.permissions.remove({ origins: [`${origin}/*`] }).catch(quiet)),
  tabs: async () => new Set((await chrome.tabs.query({})).flatMap((tab) => (tab.id === undefined ? [] : [tab.id]))),

  async runOn(sites: Site[]) {
    const wanted = new Set(sites.map((site) => site.id))
    const registered = new Set((await chrome.scripting.getRegisteredContentScripts()).map((script) => script.id))
    const gone = [...registered].filter((id) => !wanted.has(id))
    if (gone.length > 0) await chrome.scripting.unregisterContentScripts({ ids: gone })
    for (const site of SITES.filter((s) => wanted.has(s.id))) {
      if (!registered.has(site.id)) {
        await chrome.scripting.registerContentScripts([{ id: site.id, matches: site.origins, js: [PAGE_SCRIPT], runAt: 'document_idle' }])
      }
      // The tabs already open; a page that has the script ignores a second one.
      for (const tab of await chrome.tabs.query({ url: site.origins })) {
        if (tab.id !== undefined) await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: [PAGE_SCRIPT] }).catch(quiet)
      }
    }
  },

  async nudge(tabs) {
    // No answer is awaited: a page that is asleep must not hold a choice back.
    for (const tab of tabs) chrome.tabs.sendMessage(tab, { type: 'nudge' }).catch(quiet)
  },

  async wake(on) {
    const alarm = await chrome.alarms.get(ALARM)
    if (on && !alarm) await chrome.alarms.create(ALARM, { periodInMinutes: 0.5 })
    if (!on && alarm) await chrome.alarms.clear(ALARM)
  },

  async show({ all, tabs }) {
    await show(all)
    shown ??= new Map([...(await browser.tabs())].map((tab) => [tab, null]))
    for (const [tab, icon] of tabs) {
      shown.set(tab, null)
      // Set each time: going to another page clears the icon of the tab.
      await show(icon, tab).catch(quiet)
    }
    for (const [tab, icon] of shown) {
      if (tabs.has(tab) || icon === all) continue
      shown.set(tab, all)
      await show(all, tab).catch(() => shown?.delete(tab))
    }
  },

  visible: async () => (await chrome.runtime.getContexts({ contextTypes: [chrome.runtime.ContextType.TAB, chrome.runtime.ContextType.POPUP] })).length > 0,

  async system() {
    const { os } = await chrome.runtime.getPlatformInfo()
    return os === 'win' ? 'windows' : os === 'mac' ? 'macos' : 'linux'
  },
  async appAccess() {
    const { optional_permissions: optional = [] } = chrome.runtime.getManifest() as { optional_permissions?: string[] }
    if (!optional.includes('nativeMessaging')) return null
    if (!(await chrome.permissions.contains({ permissions: ['nativeMessaging'] }))) return 'no'
    // The browser gives a running worker no new function of `runtime`.
    return typeof chrome.runtime.sendNativeMessage === 'function' ? 'yes' : 'starting'
  },
  tellApp: async (news) => ((await chrome.runtime.sendNativeMessage(APP, news)) as { ok?: unknown } | undefined)?.ok === true,
  deviceName: () => t('device_name'),
}
