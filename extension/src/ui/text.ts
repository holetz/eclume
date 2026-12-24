import type en from '../../_locales/en/messages.json'

export type Key = keyof typeof en

/** Text in the browser's language, from `_locales/`. */
export function t(key: Key, value?: string | number): string {
  return chrome.i18n.getMessage(key, value === undefined ? undefined : [String(value)])
}

/** The message of an error or a state named with dashes, as the service reports it. */
export function named(prefix: 'error' | 'problem' | 'outcome', name: string): string {
  return t(`${prefix}_${name.replaceAll('-', '_')}` as Key)
}
