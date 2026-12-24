import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { unzipSync } from 'fflate'
import { beforeAll, expect, test } from 'vitest'

const FOLDER = 'dist/eclume-extension'
const ZIP = 'dist/eclume-extension.zip'
const build = () => execFileSync(process.execPath, ['scripts/build.ts'], { stdio: 'pipe' })
const sha = () => createHash('sha256').update(readFileSync(ZIP)).digest('hex')
const read = (file: string) => readFileSync(`${FOLDER}/${file}`, 'utf8')

beforeAll(() => void build())

test('the permissions are the declared ones, and nothing is granted on install', () => {
  const manifest = JSON.parse(read('manifest.json')) as Record<string, unknown>
  // A new permission needs its reason in docs/standards/code/browser-extension.md §Permissions.
  expect(manifest['permissions']).toEqual(['alarms', 'scripting', 'unlimitedStorage'])
  expect(manifest['optional_host_permissions']).toEqual(['https://*/*', 'http://localhost/*', 'http://127.0.0.1/*'])
  for (const key of ['host_permissions', 'optional_permissions', 'content_scripts', 'externally_connectable', 'web_accessible_resources']) expect(manifest).not.toHaveProperty(key)
  expect(manifest).toMatchObject({ manifest_version: 3, version: (JSON.parse(readFileSync('package.json', 'utf8')) as { version: string }).version })
})

test('the policy runs only the scripts of the package', () => {
  const { extension_pages } = (JSON.parse(read('manifest.json')) as { content_security_policy: { extension_pages: string } }).content_security_policy
  expect(extension_pages).toContain("default-src 'none'; script-src 'self';")
  expect(extension_pages).not.toMatch(/unsafe|script-src[^;]*[*:]|data:/)
  for (const page of ['popup.html', 'settings.html']) expect(read(page)).not.toMatch(/<script>|\son\w+=|https?:/)
})

test('no code reaches for markup, eval, chrome.storage, or a permission for every site', () => {
  for (const file of ['worker.js', 'page.js', 'popup.js', 'settings.js']) expect(read(file), file).not.toMatch(/innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function|chrome\.storage|window\.postMessage|all_urls/)
  // Only the settings page asks, and the page script knows neither the address nor the token.
  expect(read('settings.js')).toContain('permissions.request')
  for (const file of ['worker.js', 'page.js', 'popup.js']) expect(read(file), file).not.toContain('permissions.request')
  expect(read('page.js')).not.toMatch(/Authorization|indexedDB|fetch\(/)
})

test('the zip has the files of the folder, and the same source gives the same zip', () => {
  const zip = unzipSync(new Uint8Array(readFileSync(ZIP)))
  const names = readdirSync(FOLDER, { recursive: true, encoding: 'utf8' }).filter((name) => statSync(`${FOLDER}/${name}`).isFile()).map((name) => name.replaceAll('\\', '/'))
  expect(Object.keys(zip).sort()).toEqual(names.sort())
  expect(names).toContain('manifest.json')
  const first = sha()
  build()
  expect(sha()).toBe(first)
})
