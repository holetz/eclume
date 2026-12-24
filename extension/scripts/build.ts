// Builds the package: `dist/eclume-extension/` to load by hand and `dist/eclume-extension.zip` with the
// same files. Both paths are stable: the web page that offers the extension reads the zip.
import { cp, mkdir, readFile, readdir, rm, stat, writeFile } from 'node:fs/promises'
import { join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'
import { type Zippable, zipSync } from 'fflate'
import { manifest } from '../src/manifest.ts'

const root = fileURLToPath(new URL('..', import.meta.url))
const dist = join(root, 'dist')
const out = join(dist, 'eclume-extension')
const { version } = JSON.parse(await readFile(join(root, 'package.json'), 'utf8')) as { version: string }

await rm(dist, { recursive: true, force: true })
await mkdir(out, { recursive: true })
await build({
  absWorkingDir: root,
  entryPoints: { worker: 'src/background/main.ts', page: 'src/content/main.ts', popup: 'src/ui/popup.ts', settings: 'src/ui/settings.ts' },
  outdir: out,
  bundle: true,
  format: 'iife',
  target: 'chrome120',
  charset: 'utf8',
  // Readable on purpose: whoever loads it by hand can read what runs.
  minify: false,
  logLevel: 'warning',
})
await writeFile(join(out, 'manifest.json'), `${JSON.stringify(manifest(version), null, 2)}\n`)
for (const file of ['popup.html', 'settings.html', 'ui.css']) await cp(join(root, 'src/ui', file), join(out, file))
for (const folder of ['_locales', 'icons']) await cp(join(root, folder), join(out, folder), { recursive: true })

const files: Zippable = {}
const names = (await readdir(out, { recursive: true })).sort()
for (const name of names) {
  const path = join(out, name)
  if ((await stat(path)).isFile()) files[relative(out, path).replaceAll('\\', '/')] = new Uint8Array(await readFile(path))
}
// A fixed date, so the same source gives the same file.
await writeFile(join(dist, 'eclume-extension.zip'), zipSync(files, { level: 9, mtime: new Date(1980, 0, 1) }))
console.log(`dist/eclume-extension.zip  ${version}  ${Object.keys(files).length} files`)
