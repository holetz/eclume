// Splitting a recording after the fact: the cut points offered, the parts' durations, the 30 s limit
// and the request polled until the new recordings exist (contract 2.31.0).
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, type Schemas } from '../../api/client'
import { unwrap } from '../../api/problem'
import type { Marker } from './markers'

export type RecordingSplit = Schemas['RecordingSplit']

/** Each part keeps at least this much audio (the server answers 422 below it). */
export const MIN_PART_MS = 30_000
/** How often the open split is polled. */
export const SPLIT_POLL_MS = 1_500

export interface CutPoint {
  atMs: number
  /** The marker the point comes from; `null` for the player's current position. */
  marker: Marker | null
  /** The point where the meeting tracks say a second call begins. */
  meeting?: boolean
}

/** The current position first, then the markers in time order; a marker on the same instant replaces it. */
export function cutPoints(
  markers: readonly Marker[],
  currentMs: number,
  secondCallMs: number | null = null,
): CutPoint[] {
  const current = Math.round(currentMs)
  const fromMarkers: CutPoint[] = [...markers]
    .sort((a, b) => a.at_ms - b.at_ms)
    .map((marker) => ({ atMs: marker.at_ms, marker }))
  const onMarker = fromMarkers.some((point) => point.atMs === current)
  const points = onMarker ? fromMarkers : [{ atMs: current, marker: null }, ...fromMarkers]
  if (secondCallMs === null) return points
  // It replaces whatever sits on the same instant, so each value is offered once.
  return [{ atMs: secondCallMs, marker: null, meeting: true }, ...points.filter((p) => p.atMs !== secondCallMs)]
}

/** The parts' durations: before and after the cut. */
export function partDurations(atMs: number, durationMs: number): [number, number] {
  return [atMs, Math.max(0, durationMs - atMs)]
}

/** Whether both sides keep at least `MIN_PART_MS`. */
export function withinLimits(atMs: number, durationMs: number): boolean {
  const [first, second] = partDurations(atMs, durationMs)
  return first >= MIN_PART_MS && second >= MIN_PART_MS
}

/** A split still in progress, polled until it ends. */
export function isOpen(split: RecordingSplit | undefined): boolean {
  return split !== undefined && (split.state === 'queued' || split.state === 'running')
}

export const splitKey = (id: string) => ['recording-split', id] as const

/** Asks for the split; 202 (new) and 200 (the same one already open) both return it. */
export function useRequestSplit(recordingId: string) {
  return useMutation({
    mutationFn: (body: Schemas['RecordingSplitRequest']) =>
      unwrap(
        api.POST('/api/v1/recordings/{recording_id}/split', {
          params: { path: { recording_id: recordingId } },
          body,
        }),
      ),
  })
}

/** Polls the split while it is `queued` or `running`; on `done`, the library is refreshed. */
export function useSplit(splitId: string | null) {
  const queryClient = useQueryClient()
  return useQuery({
    queryKey: splitKey(splitId ?? ''),
    enabled: splitId !== null,
    queryFn: async () => {
      const split = await unwrap(
        api.GET('/api/v1/recording-splits/{split_id}', {
          params: { path: { split_id: splitId ?? '' } },
        }),
      )
      if (split.state === 'done') void queryClient.invalidateQueries({ queryKey: ['recordings'] })
      return split
    },
    refetchInterval: (query) => (isOpen(query.state.data) ? SPLIT_POLL_MS : false),
  })
}
