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
  for (const origin of ['http://teams.microsoft.com', 'https://teams.microsoft.com.example.com', 'https://example.com', 'https://teams.microsoft.com:8443', 'null']) expect(siteOf(origin)).toBeUndefined()
})

for (const site of SITES) siteBehaviour(site)
