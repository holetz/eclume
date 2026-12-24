import en from '../../_locales/en/messages.json'
import pt from '../../_locales/pt_BR/messages.json'

export type Key = keyof typeof en

/** The same catalogs the browser reads, built into each file that shows text. */
const CATALOGS: Partial<Record<string, Record<string, { message: string }>>> = { en, pt_BR: pt }

/**
 * Right after the install the browser can answer every text with an empty string, for as long as the page
 * lives. The catalogs built in are looked up then, in the order the browser would: language and region,
 * language, English.
 */
function built(key: Key, value?: string | number): string {
  const language = chrome.i18n.getUILanguage().replace('-', '_')
  const catalog = CATALOGS[language] ?? CATALOGS[language.split('_')[0] ?? ''] ?? CATALOGS['en']
  return catalog?.[key]?.message.replace('$VALUE$', String(value ?? '')) ?? ''
}

/** Text in the browser's language, from `_locales/`. */
export function t(key: Key, value?: string | number): string {
  return chrome.i18n.getMessage(key, value === undefined ? undefined : [String(value)]) || built(key, value)
}

/** The message of an error or a state named with dashes, as the service reports it. */
export function named(prefix: 'error' | 'problem' | 'outcome', name: string): string {
  return t(`${prefix}_${name.replaceAll('-', '_')}` as Key)
}
