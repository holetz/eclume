// The built extension in a clean Chromium with a temporary profile, over synthetic pages and a mock
// server. Needs `npm run build` first. Extensions run only in the full Chromium, never in the headless shell.
import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: 'e2e',
  timeout: 90_000,
  expect: { timeout: 20_000 },
  fullyParallel: true,
  forbidOnly: Boolean(process.env['CI']),
  retries: process.env['CI'] ? 1 : 0,
  reporter: [['list']],
})
