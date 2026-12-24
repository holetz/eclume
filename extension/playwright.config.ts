// The built extension in a clean Chromium with a temporary profile, over the synthetic page of each site of
// the registry and a mock server. Needs `npm run build` first. Extensions run only in the full Chromium, never in the headless shell.
import { defineConfig } from '@playwright/test'
import { SITES } from './src/sites/registry.ts'

export default defineConfig<{ siteId: string }>({
  testDir: 'e2e',
  timeout: 90_000,
  expect: { timeout: 20_000 },
  fullyParallel: true,
  forbidOnly: Boolean(process.env['CI']),
  retries: process.env['CI'] ? 1 : 0,
  reporter: [['list']],
  projects: [
    { name: 'external', testMatch: 'external.spec.ts' },
    ...SITES.map(({ id }) => ({ name: id, testIgnore: 'external.spec.ts', use: { siteId: id } })),
  ],
})
