// Builds the package and writes the committed copies: the web page offers one and the desktop app installs the
// other. A browser takes an update only when its version is higher, so changed files raise the version here.
// docs/standards/code/browser-extension.md §The package.
import { execFileSync } from 'node:child_process'
import { copyFileSync, existsSync, mkdirSync, readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { strFromU8, unzipSync } from 'fflate'

export const COPIES = ['../web/public/packages/eclume-extension.zip', '../desktop/browser-extension/eclume-extension.zip']
const root = fileURLToPath(new URL('..', import.meta.url))
const BUILT = join(root, 'dist/eclume-extension.zip')

function read(zip: Uint8Array): { version: string; files: string } {
  const { 'manifest.json': manifest, ...files } = unzipSync(zip)
  if (!manifest) throw new Error('no manifest.json in the package')
  const { version, ...rest } = JSON.parse(strFromU8(manifest)) as { version: string }
  const names = Object.keys(files).sort()
  return { version, files: JSON.stringify([rest, names.map((name) => [name, Buffer.from(files[name] as Uint8Array).toString('base64')])]) }
}

const numbers = (version: string) => version.split('.').map(Number) as [number, number, number]

/** The version `built` must have to replace `committed` in a browser, or null when the one it has will do. */
export function raise(built: Uint8Array, committed: Uint8Array): string | null {
  const next = read(built)
  const last = read(committed)
  if (next.files === last.files && next.version === last.version) return null
  const [a, b] = [numbers(next.version), numbers(last.version)]
  const differs = a.findIndex((n, i) => n !== b[i])
  if (differs >= 0 && (a[differs] as number) > (b[differs] as number)) return null
  return `${b[0]}.${b[1]}.${b[2] + 1}`
}

function pack(): void {
  const build = () => execFileSync(process.execPath, [join(root, 'scripts/build.ts')], { stdio: 'inherit' })
  build()
  for (const copy of COPIES.map((path) => join(root, path)).filter(existsSync)) {
    const version = raise(readFileSync(BUILT), readFileSync(copy))
    if (!version) continue
    execFileSync('npm', ['version', version, '--no-git-tag-version'], { cwd: root, stdio: 'inherit' })
    build()
  }
  for (const copy of COPIES.map((path) => join(root, path))) {
    mkdirSync(dirname(copy), { recursive: true })
    copyFileSync(BUILT, copy)
  }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) pack()
