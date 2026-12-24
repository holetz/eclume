import { execFileSync } from 'node:child_process'
import { cpSync, mkdtempSync, readFileSync, rmSync, symlinkSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { unzipSync } from 'fflate'
import { afterAll, expect, test } from 'vitest'
import { COPIES } from '../scripts/pack.ts'

// The web page offers a committed copy of the package (holetz/eclume#808): web/ is all its image gets. The
// desktop app installs another (holetz/eclume#818).
// Built apart, so it does not race package.test.ts over dist/.
const work = mkdtempSync(join(tmpdir(), 'eclume-extension-'))
afterAll(() => rmSync(work, { recursive: true, force: true }))

const files = (path: string) =>
  Object.fromEntries(
    Object.entries(unzipSync(new Uint8Array(readFileSync(path))))
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([name, bytes]) => [name, Buffer.from(bytes).toString('base64')]),
  )

test('the packages the web offers and the desktop app installs are the one this source builds', () => {
  for (const entry of ['src', 'scripts', 'icons', '_locales', 'package.json', 'tsconfig.json']) cpSync(entry, join(work, entry), { recursive: true })
  symlinkSync(resolve('node_modules'), join(work, 'node_modules'), 'junction')
  execFileSync(process.execPath, ['scripts/build.ts'], { cwd: work, stdio: 'pipe' })

  const built = files(join(work, 'dist/eclume-extension.zip'))
  for (const copy of COPIES) expect(files(copy), 'stale: run `npm --prefix web run pack:extension` and commit what it changes').toEqual(built)
}, 60_000)
