import { readFileSync, readdirSync } from 'node:fs'
import { expect, test } from 'vitest'
import { SITES, siteOf } from '../../src/sites/registry.ts'
import { PAGES } from '../pages/index.ts'
import { siteBehaviour } from './behaviour.ts'

test('every site has a synthetic page, one id and exact https hosts', () => {
  expect(SITES.map((site) => site.id).sort()).toEqual(Object.keys(PAGES).sort())
  expect(new Set(SITES.map((site) => site.id)).size).toBe(SITES.length)
  for (const origin of SITES.flatMap((site) => site.origins)) expect(origin).toMatch(/^https:\/\/[a-z.]+\/\*$/)
})

test('only the exact origins of a site are the site', () => {
  expect(siteOf('https://teams.microsoft.com')?.id).toBe('teams')
  expect(siteOf('https://meet.google.com')?.id).toBe('meet')
  for (const origin of ['http://teams.microsoft.com', 'https://teams.microsoft.com.example.com', 'https://example.com', 'http://meet.google.com', 'https://meet.google.com.example.com', 'https://google.com', 'https://teams.microsoft.com:8443', 'null']) expect(siteOf(origin)).toBeUndefined()
})

/** The places where `source` names a site: its id, its product name or one of its hosts. */
function names(source: string): string[] {
  const words = SITES.flatMap((site) => [site.id, site.name, ...site.origins.map((origin) => new URL(origin).hostname)])
  return words.filter((word) => new RegExp(`(?<![\\w-])${word.replaceAll('.', '\\.')}(?![\\w-])`, 'i').test(source))
}

test('no code outside src/sites names a site', () => {
  expect(names("{ platform: 'teams' }")).toEqual(['teams'])
  const files = readdirSync('src', { recursive: true, encoding: 'utf8' }).filter((file) => /\.(ts|html|css)$/.test(file) && !/^sites[\\/]/.test(file))
  expect(files.length).toBeGreaterThan(10)
  expect(files.filter((file) => names(readFileSync(`src/${file}`, 'utf8')).length > 0)).toEqual([])
})

for (const site of SITES) siteBehaviour(site)
