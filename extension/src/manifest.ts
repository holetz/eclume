/** The manifest, from the version in package.json. docs/standards/code/browser-extension.md §Permissions. */
export function manifest(version: string): chrome.runtime.ManifestV3 & Record<string, unknown> {
  return {
    manifest_version: 3,
    name: '__MSG_name__',
    short_name: '__MSG_short_name__',
    description: '__MSG_description__',
    default_locale: 'en',
    version,
    minimum_chrome_version: '120',
    // Public half of a key nobody keeps: it fixes the extension's id, so loading a newer package from
    // another folder keeps the connection and the calls not sent yet.
    key: KEY,
    icons: { 16: 'icons/16.png', 32: 'icons/32.png', 48: 'icons/48.png', 128: 'icons/128.png' },
    action: { default_popup: 'popup.html', default_icon: { 16: 'icons/16.png', 32: 'icons/32.png' } },
    options_ui: { page: 'settings.html', open_in_tab: true },
    background: { service_worker: 'worker.js' },
    permissions: ['alarms', 'scripting', 'unlimitedStorage'],
    // Asked at a press too: a new required permission would make the browser turn the extension off on update.
    optional_permissions: ['nativeMessaging'],
    // What may be asked, not what is granted: the address of a self-hosted server is unknown here. The
    // code asks for one exact origin at a time, at a person's click.
    optional_host_permissions: ['https://*/*', 'http://localhost/*', 'http://127.0.0.1/*'],
    content_security_policy: {
      extension_pages:
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src https: http://localhost:* http://127.0.0.1:*; form-action 'none'; base-uri 'none'; frame-ancestors 'none'",
    },
    // A private window leaves nothing on the disk, and the calls not sent yet are on the disk.
    incognito: 'not_allowed',
  }
}

/**
 * Firefox's: an event page instead of a worker, an id of its own, and the declaration of what is sent.
 * docs/standards/code/browser-extension.md §Firefox.
 */
export function firefoxManifest(version: string): Record<string, unknown> {
  const shared: Record<string, unknown> = { ...manifest(version) }
  delete shared['key']
  // The desktop app registers itself only in the browsers it installs the extension in.
  delete shared['optional_permissions']
  delete shared['minimum_chrome_version']
  return {
    ...shared,
    background: { scripts: ['worker.js'] },
    browser_specific_settings: {
      gecko: {
        id: FIREFOX_ID,
        // The first Firefox that knows the data declaration.
        strict_min_version: '140.0',
        // What goes to the person's own server: what was said, who said it and the title of the call.
        data_collection_permissions: { required: ['personalCommunications', 'personallyIdentifyingInfo', 'websiteContent'] },
      },
    },
  }
}

export const FIREFOX_ID = 'extension@eclume'

const KEY = 'MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA4RyJQ5FkUYO7F8W17xTBd7ZdtdST8t6r7UUCOmTDZc7uvTp7gDDEnD9+yj2GzzB1A0ui/xskFvSd8No+srZesWDl5Yyrf+vjhwxKtx3sVy/dRSC31flGXPCuAmRJHm/06ZepDmXqoJG67rZkVVzeH7pVEgSABbtPIMGj1BeF+FW0kRU9mUljqp1ZUfTOYGHp9RuGDr6Y4QXTHWy4P4P0Pci34FRFJyn+Lkb1FtEPs/NRyCNCJh88NT/IEK690wT67ttNmx1bCBjtquVu4HyZMmXZ/CsKQl5/NlLxZYvK4J4dZBNnc/zvp1Z8DqPi1zMG3vWHR+C9xrTikVe64lbwRwIDAQAB'
