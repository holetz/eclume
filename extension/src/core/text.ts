/** Text as the server can store it: valid Unicode, no control characters, single spaces. */
export function clean(value: string): string {
  // eslint-disable-next-line no-control-regex -- the control characters are what is removed
  return value.toWellFormed().replace(/[\u0000-\u001f\u007f-\u009f\s]+/g, ' ').trim()
}

/** Pieces of at most `max` characters. The server counts code points, so an emoji is never cut in half. */
export function pieces(value: string, max: number): string[] {
  const points = Array.from(value)
  if (points.length <= max) return [value]
  const out: string[] = []
  for (let i = 0; i < points.length; i += max) out.push(points.slice(i, i + max).join(''))
  return out
}

export function clip(value: string, max: number): string {
  return pieces(value, max)[0] ?? ''
}

const segmenter = new Intl.Segmenter(undefined, { granularity: 'word' })

function words(value: string): string[] {
  return Array.from(segmenter.segment(value.toLowerCase())).filter((s) => s.isWordLike).map((s) => s.segment)
}

/** Whether `next` is `previous` grown or corrected, and not something else said after it. */
export function continues(previous: string, next: string): boolean {
  if (next.startsWith(previous) || previous.startsWith(next)) return true
  const before = words(previous)
  const after = words(next)
  const left = [...after]
  let common = 0
  for (const word of before) {
    const at = left.indexOf(word)
    if (at < 0) continue
    left.splice(at, 1)
    common += 1
  }
  return common > 0 && common / Math.min(before.length, after.length) >= 0.6
}
