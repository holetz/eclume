import type { Segment } from './segments'

/** The longest a speaker sample plays, in ms. */
export const SAMPLE_MAX_MS = 8000

export interface SpeakerSample {
  startMs: number
  endMs: number
}

/**
 * A short sample of a speaker's voice: the start of their longest segment, capped at `SAMPLE_MAX_MS`.
 * `null` when the speaker has no segment with a positive duration.
 */
export function pickSample(
  segments: readonly Pick<Segment, 'speaker_id' | 'start_ms' | 'end_ms'>[],
  speakerId: string,
): SpeakerSample | null {
  let best: Pick<Segment, 'start_ms' | 'end_ms'> | null = null
  for (const segment of segments) {
    if (segment.speaker_id !== speakerId) continue
    const length = segment.end_ms - segment.start_ms
    if (length <= 0) continue
    if (!best || length > best.end_ms - best.start_ms) best = segment
  }
  if (!best) return null
  return { startMs: best.start_ms, endMs: Math.min(best.end_ms, best.start_ms + SAMPLE_MAX_MS) }
}
