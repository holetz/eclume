import react from '@vitejs/plugin-react'
import { configDefaults, defineConfig } from 'vitest/config'

// A biblioteca posiciona as gravações pela hora local: os testes fixam o fuso das fixtures do mock,
// para passarem igual na estação e no host de build.
process.env.TZ = 'America/Sao_Paulo'

export default defineConfig({
  plugins: [react()],
  // O @ffmpeg/ffmpeg cria o próprio worker por URL relativa; o pré-bundle do Vite a quebraria.
  optimizeDeps: { exclude: ['@ffmpeg/ffmpeg'] },
  server: {
    // Origem única: em dev, /api vai para o backend ou, por padrão, para o mock (Prism).
    proxy: { '/api': process.env.ECLUME_API_URL ?? 'http://127.0.0.1:4010' },
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test-setup.ts'],
    // Telas inteiras (gravação, biblioteca) sobre jsdom passam de 5 s com a suíte toda em paralelo.
    // No GitHub Actions runner (CI=true) the load is not ours: wider budget, fewer workers.
    testTimeout: process.env.CI ? 45_000 : 15_000,
    // `preloadRoute` loads a whole page in `beforeAll`: with slow file reads it passes vitest's 10 s default.
    hookTimeout: process.env.CI ? 45_000 : 15_000,
    ...(process.env.CI ? { maxWorkers: 2 } : {}),
    // Os testes de navegador rodam só por `npm run test:browser` (vitest.browser.config.ts).
    exclude: [...configDefaults.exclude, '**/*.browser.test.{ts,tsx}', 'e2e/**', 'e2e-real/**', 'e2e-prod/**'],
  },
})
