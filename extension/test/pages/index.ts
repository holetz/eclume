import type { SyntheticPage } from './page.ts'
import { MeetPage } from './meet.ts'
import { TeamsPage } from './teams.ts'

/** The synthetic page of each site, by the site's id. Every site of the registry has one. */
export const PAGES: Record<string, new (doc: Document) => SyntheticPage> = { teams: TeamsPage, meet: MeetPage }
