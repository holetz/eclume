// The Firefox the suite runs in: Mozilla's own build, pinned by version and hash. Playwright's "firefox" is a
// patched engine that loads no extension. ECLUME_FIREFOX points at another binary instead.
import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { existsSync } from 'node:fs'
import { mkdir, mkdtemp, rename, rm, writeFile } from 'node:fs/promises'
import { homedir } from 'node:os'
import { join } from 'node:path'

const VERSION = '162.0'
const SHA256 = '3cd015b2a42a2ae679680bfc711c3fcc1e18efc76c0c1a91e3a020b5a1747c03'
const URL_ = `https://archive.mozilla.org/pub/firefox/releases/${VERSION}/linux-x86_64/en-US/firefox-${VERSION}.tar.xz`

export default async function install(): Promise<void> {
  if (process.env['ECLUME_FIREFOX']) return
  if (process.platform !== 'linux' || process.arch !== 'x64') throw new Error('set ECLUME_FIREFOX to a Firefox binary')
  const cache = join(homedir(), '.cache/eclume-firefox')
  const target = join(cache, VERSION)
  if (!existsSync(join(target, 'firefox/firefox'))) {
    const response = await fetch(URL_)
    if (!response.ok) throw new Error(`${URL_}: ${response.status}`)
    const archive = Buffer.from(await response.arrayBuffer())
    const hash = createHash('sha256').update(archive).digest('hex')
    if (hash !== SHA256) throw new Error(`${URL_}: SHA-256 is ${hash}, expected ${SHA256}`)
    await mkdir(cache, { recursive: true })
    const work = await mkdtemp(join(cache, 'part-'))
    try {
      await writeFile(join(work, 'firefox.tar.xz'), archive)
      execFileSync('tar', ['-xJf', join(work, 'firefox.tar.xz'), '-C', work])
      await rm(join(work, 'firefox.tar.xz'))
      await rm(target, { recursive: true, force: true })
      await rename(work, target)
    } finally {
      await rm(work, { recursive: true, force: true })
    }
  }
  process.env['ECLUME_FIREFOX'] = join(target, 'firefox/firefox')
}
