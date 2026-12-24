// The built Firefox package in a real Firefox with a temporary profile, over the synthetic page of each site of
// the registry and a mock server. Needs `npm run build` first. Playwright is the runner only: see firefox/.
import { defineConfig } from '@playwright/test'
import { SITES } from './src/sites/registry.ts'

export default defineConfig<{ siteId: string }>({
  testDir: 'firefox',
  globalSetup: './firefox/install.ts',
  timeout: 120_000,
  expect: { timeout: 20_000 },
  fullyParallel: true,
  forbidOnly: Boolean(process.env['CI']),
  retries: process.env['CI'] ? 1 : 0,
  reporter: [['list']],
  projects: SITES.map(({ id }) => ({ name: id, use: { siteId: id } })),
})
