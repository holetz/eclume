// Builds the two packages of the one source: `dist/eclume-extension/` (Chrome and Edge) and
// `dist/eclume-firefox/` (Firefox), each to load by hand and with a `.zip` of the same files. The paths are
// stable: the web page that offers the extension reads the Chromium zip.
import { cp, mkdir, readFile, readdir, rm, stat, writeFile } from 'node:fs/promises'
import { join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'
import { type Zippable, zipSync } from 'fflate'
import { firefoxManifest, manifest } from '../src/manifest.ts'

const root = fileURLToPath(new URL('..', import.meta.url))
const dist = join(root, 'dist')
const { version } = JSON.parse(await readFile(join(root, 'package.json'), 'utf8')) as { version: string }

const WORKER = { worker: 'src/background/main.ts', settings: 'src/ui/settings.ts' }
const PAGES = { page: 'src/content/main.ts', popup: 'src/ui/popup.ts' }

/** `dist/<name>/` and `dist/<name>.zip`. `inject` goes into the files that ask the browser for permissions. */
async function pack(name: string, manifestJson: object, target: string, inject: string[] = []): Promise<void> {
  const out = join(dist, name)
  await mkdir(out, { recursive: true })
  for (const { entryPoints, shim } of [{ entryPoints: WORKER, shim: inject }, { entryPoints: PAGES, shim: [] }]) {
    await build({
      absWorkingDir: root,
      entryPoints,
      inject: shim,
      outdir: out,
      bundle: true,
      format: 'iife',
      target,
      charset: 'utf8',
      // Readable on purpose: whoever loads it by hand can read what runs.
      minify: false,
      logLevel: 'warning',
    })
  }
  await writeFile(join(out, 'manifest.json'), `${JSON.stringify(manifestJson, null, 2)}\n`)
  for (const file of ['popup.html', 'settings.html', 'ui.css']) await cp(join(root, 'src/ui', file), join(out, file))
  for (const folder of ['_locales', 'icons']) await cp(join(root, folder), join(out, folder), { recursive: true })

  const files: Zippable = {}
  const names = (await readdir(out, { recursive: true })).sort()
  for (const file of names) {
    const path = join(out, file)
    if ((await stat(path)).isFile()) files[relative(out, path).replaceAll('\\', '/')] = new Uint8Array(await readFile(path))
  }
  // A fixed date, so the same source gives the same file.
  await writeFile(join(dist, `${name}.zip`), zipSync(files, { level: 9, mtime: new Date(1980, 0, 1) }))
  console.log(`dist/${name}.zip  ${version}  ${Object.keys(files).length} files`)
}

await rm(dist, { recursive: true, force: true })
await pack('eclume-extension', manifest(version), 'chrome120')
await pack('eclume-firefox', firefoxManifest(version), 'firefox140', [join(root, 'src/firefox/permissions.ts')])
