import { expect, test } from 'vitest'
import { cutNames, withoutSuffix } from '../../src/core/names.ts'

test.each([
  ['Alex Example - Branch 12', 'Alex Example'],
  ['Alex Example - Branch 12 - Guest', 'Alex Example'],
  ['Alex Example', 'Alex Example'],
  ['Ana-Maria Example', 'Ana-Maria Example'],
  ['Alex Example -', 'Alex Example -'],
  [' - Branch 12', ' - Branch 12'],
])('%s is sent as %s', (name, short) => expect(withoutSuffix(name)).toBe(short))

test('two people whose names would become the same keep theirs whole, and the others are cut', () => {
  const names = ['Alex Example - Branch 12', 'Alex Example - Branch 30', 'Sam Sample - Branch 12', 'Alex Example - Branch 12']
  const turns = names.map((name, i) => ({ seq: i, name, text: 'Yes.', startAt: i, endAt: i }))
  expect(cutNames(turns).map((turn) => turn.name)).toEqual(['Alex Example - Branch 12', 'Alex Example - Branch 30', 'Sam Sample', 'Alex Example - Branch 12'])
})
