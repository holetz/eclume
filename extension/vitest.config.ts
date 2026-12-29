import { configDefaults, defineConfig } from 'vitest/config'
import { SITES } from './src/sites/registry.ts'

// The suites of what a person did run once more over the page of every site after the first.
const PERSON = ['person', 'matrix', 'crossing', 'choice', 'follow'].map((name) => `test/background/${name}.test.ts`)

export default defineConfig({
  test: {
    restoreMocks: true,
    projects: [
      { extends: true, test: { name: 'all', include: ['test/**/*.test.ts'], exclude: configDefaults.exclude } },
      ...SITES.slice(1).map(({ id }) => ({ extends: true as const, test: { name: id, include: PERSON, env: { ECLUME_SITE: id } } })),
    ],
  },
})
