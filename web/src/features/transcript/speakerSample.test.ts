import { describe, expect, it } from 'vitest'
import { pickSample, SAMPLE_MAX_MS } from './speakerSample'

const seg = (speaker_id: string, start_ms: number, end_ms: number) => ({ speaker_id, start_ms, end_ms })

describe('pickSample', () => {
  it('takes the speaker\'s longest segment', () => {
    const segments = [seg('a', 0, 1000), seg('b', 1000, 9000), seg('a', 9000, 12000)]
    expect(pickSample(segments, 'a')).toEqual({ startMs: 9000, endMs: 12000 })
  })

  it('caps the sample length', () => {
    expect(pickSample([seg('a', 5000, 60000)], 'a')).toEqual({ startMs: 5000, endMs: 5000 + SAMPLE_MAX_MS })
  })

  it('is null without a usable segment', () => {
    expect(pickSample([seg('b', 0, 1000), seg('a', 2000, 2000)], 'a')).toBeNull()
  })
})
