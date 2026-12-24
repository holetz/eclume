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

const KEY = 'MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA4RyJQ5FkUYO7F8W17xTBd7ZdtdST8t6r7UUCOmTDZc7uvTp7gDDEnD9+yj2GzzB1A0ui/xskFvSd8No+srZesWDl5Yyrf+vjhwxKtx3sVy/dRSC31flGXPCuAmRJHm/06ZepDmXqoJG67rZkVVzeH7pVEgSABbtPIMGj1BeF+FW0kRU9mUljqp1ZUfTOYGHp9RuGDr6Y4QXTHWy4P4P0Pci34FRFJyn+Lkb1FtEPs/NRyCNCJh88NT/IEK690wT67ttNmx1bCBjtquVu4HyZMmXZ/CsKQl5/NlLxZYvK4J4dZBNnc/zvp1Z8DqPi1zMG3vWHR+C9xrTikVe64lbwRwIDAQAB'
