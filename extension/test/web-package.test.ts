import { execFileSync } from 'node:child_process'
import { cpSync, mkdtempSync, readFileSync, rmSync, symlinkSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { unzipSync } from 'fflate'
import { afterAll, expect, test } from 'vitest'

// The web page offers a committed copy of the package (holetz/eclume#808): web/ is all its image gets.
const OFFERED = '../web/public/packages/eclume-extension.zip'
// Built apart, so it does not race package.test.ts over dist/.
const work = mkdtempSync(join(tmpdir(), 'eclume-extension-'))
afterAll(() => rmSync(work, { recursive: true, force: true }))

const files = (path: string) =>
  Object.fromEntries(
    Object.entries(unzipSync(new Uint8Array(readFileSync(path))))
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([name, bytes]) => [name, Buffer.from(bytes).toString('base64')]),
  )

test('the package the web offers is the one this source builds', () => {
  for (const entry of ['src', 'scripts', 'icons', '_locales', 'package.json', 'tsconfig.json']) cpSync(entry, join(work, entry), { recursive: true })
  symlinkSync(resolve('node_modules'), join(work, 'node_modules'), 'junction')
  execFileSync(process.execPath, ['scripts/build.ts'], { cwd: work, stdio: 'pipe' })

  expect(files(OFFERED), 'stale: run `npm --prefix web run pack:extension` and commit the zip').toEqual(
    files(join(work, 'dist/eclume-extension.zip')),
  )
}, 60_000)
