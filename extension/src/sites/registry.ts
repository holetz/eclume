import type { Site } from './adapter.ts'
import { meet } from './meet.ts'
import { teams } from './teams.ts'

/**
 * The meeting sites the extension reads. Adding one is its adapter file, its line here and its page in
 * `test/pages/index.ts`; docs/standards/code/browser-extension.md §A new site.
 */
export const SITES: readonly Site[] = [teams, meet]

/** The site of an address, or undefined. Only exact hosts match. */
export function siteOf(origin: string): Site | undefined {
  return SITES.find((site) => site.origins.includes(`${origin}/*`))
}
