import type { Turn } from './model.ts'

/** An organization writes the unit or the company after the name: "Alex Example - Branch 12". */
const SUFFIX = ' - '

/** The name without what the organization adds to it. A name that is only a suffix stays as it is. */
export function withoutSuffix(name: string): string {
  const at = name.indexOf(SUFFIX)
  return at > 0 ? name.slice(0, at).trim() || name : name
}

/** The turns with the names cut. Two people whose names would become the same one keep theirs whole. */
export function cutNames(turns: Turn[]): Turn[] {
  const owners = new Map<string, Set<string>>()
  for (const { name } of turns) {
    const short = withoutSuffix(name)
    owners.set(short, (owners.get(short) ?? new Set()).add(name))
  }
  return turns.map((turn) => {
    const short = withoutSuffix(turn.name)
    return owners.get(short)?.size === 1 ? { ...turn, name: short } : turn
  })
}
