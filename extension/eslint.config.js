import js from '@eslint/js'
import { defineConfig, globalIgnores } from 'eslint/config'
import globals from 'globals'
import tseslint from 'typescript-eslint'

// The page is untrusted and the extension pages hold the token: text never becomes markup or code.
const markup = [
  { selector: "MemberExpression[property.name=/^(innerHTML|outerHTML|insertAdjacentHTML|srcdoc)$/]", message: 'Build nodes with textContent: page text is untrusted.' },
  { selector: "CallExpression[callee.property.name=/^(write|writeln|createContextualFragment|parseFromString)$/]", message: 'Build nodes with textContent: page text is untrusted.' },
]
const site = { regex: '/sites/', message: 'The core knows no site: go through src/sites/registry.ts, from the background or the page script.' }

export default defineConfig([
  globalIgnores(['dist', 'test-results', 'playwright-report']),
  {
    files: ['**/*.ts'],
    extends: [js.configs.recommended, tseslint.configs.strict],
    languageOptions: { ecmaVersion: 2023, globals: { ...globals.browser, ...globals.webextensions } },
    rules: { 'no-eval': 'error', 'no-implied-eval': 'error', 'no-new-func': 'error', 'no-restricted-syntax': ['error', ...markup] },
  },
  { files: ['src/core/**/*.ts'], rules: { 'no-restricted-imports': ['error', { patterns: [site] }], 'no-restricted-globals': ['error', 'chrome'] } },
])
