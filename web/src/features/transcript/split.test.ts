import { describe, expect, it } from 'vitest'
import { fixtures } from '../../test/fixtures'
import { cutPoints, isOpen, MIN_PART_MS, partDurations, withinLimits } from './split'

describe('split', () => {
  const markers = fixtures.markerPage().items

  it('offers the current position first, then the markers in time order', () => {
    const points = cutPoints([...markers].reverse(), 60_400.4)
    expect(points.map((point) => point.atMs)).toEqual([60_400, 42_000, 131_500])
    expect(points[0].marker).toBeNull()
    expect(points[1].marker?.id).toBe(markers[0].id)
  })

  it('a marker on the current instant replaces the position', () => {
    expect(cutPoints(markers, 42_000).map((point) => point.marker?.id)).toEqual([markers[0].id, markers[1].id])
  })

  it('gives both parts and keeps 30 s on each side', () => {
    expect(partDurations(42_000, 166_000)).toEqual([42_000, 124_000])
    expect(withinLimits(MIN_PART_MS, 2 * MIN_PART_MS)).toBe(true)
    expect(withinLimits(MIN_PART_MS - 1, 166_000)).toBe(false)
    expect(withinLimits(166_000 - MIN_PART_MS + 1, 166_000)).toBe(false)
  })

  it('polls only a queued or running split', () => {
    expect(isOpen(fixtures.recordingSplitQueued())).toBe(true)
    expect(isOpen({ ...fixtures.recordingSplitQueued(), state: 'running' })).toBe(true)
    expect(isOpen(fixtures.recordingSplitDone())).toBe(false)
    expect(isOpen(undefined)).toBe(false)
  })
})
