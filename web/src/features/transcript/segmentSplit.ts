// Splitting a segment in two at a word (contract 2.37.0): the boundaries its words offer, the preview
// of both parts by the server's rules, the transcript read with words and the split itself. The
// recording split is another feature (`split.ts`).
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type Schemas } from "../../api/client";
import { ApiError, unwrap } from "../../api/problem";
import { transcriptKey } from "./queries";
import type { Segment } from "./segments";

export type Word = NonNullable<Segment["words"]>[number];

export interface SplitPart {
  text: string;
  start_ms: number;
  end_ms: number;
}

const timed = (words: readonly Word[]) =>
  words.filter((w) => w.start_ms != null && w.end_ms != null);

/**
 * The two parts of a split before word `atWord`, or `null` when the server would refuse it: the index
 * outside `1..words.length - 1` or a side without a timed word. The outer edges stay.
 */
export function splitPreview(
  segment: Segment,
  atWord: number,
): [SplitPart, SplitPart] | null {
  const words = segment.words ?? [];
  if (atWord < 1 || atWord >= words.length) return null;
  const first = words.slice(0, atWord);
  const second = words.slice(atWord);
  const firstTimed = timed(first);
  const secondTimed = timed(second);
  if (firstTimed.length === 0 || secondTimed.length === 0) return null;
  const { start_ms: start, end_ms: end } = segment;
  const firstEnd = Math.min(
    Math.max(start, ...firstTimed.map((w) => w.end_ms as number)),
    end,
  );
  const secondStart = Math.max(
    Math.min(end, ...secondTimed.map((w) => w.start_ms as number)),
    start,
  );
  const text = (part: readonly Word[]) => part.map((w) => w.text).join(" ");
  return [
    { text: text(first), start_ms: start, end_ms: firstEnd },
    { text: text(second), start_ms: secondStart, end_ms: end },
  ];
}

/** The word indexes a split may start its second part at. */
export function splitBoundaries(segment: Segment): number[] {
  const count = segment.words?.length ?? 0;
  return Array.from({ length: Math.max(0, count - 1) }, (_, i) => i + 1).filter(
    (atWord) => splitPreview(segment, atWord) !== null,
  );
}

export const transcriptWordsKey = (id: string) =>
  ["transcript", id, "words"] as const;

/** The transcript with words, read fresh when the splitter opens: its `revision` is the `base_revision`. */
export function useTranscriptWords(id: string) {
  return useQuery({
    queryKey: transcriptWordsKey(id),
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/transcripts/{transcript_id}", {
          params: { path: { transcript_id: id }, query: { include: "words" } },
        }),
      ),
    staleTime: 0,
    gcTime: 0,
  });
}

/**
 * Splits the segment; the returned transcript replaces the list's cache. On 409 `transcript_changed`
 * the words are read again, so the next choice goes over the current revision.
 */
export function useSegmentSplit(transcriptId: string, segmentId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: Schemas["SegmentSplit"]) =>
      unwrap(
        api.POST(
          "/api/v1/transcripts/{transcript_id}/segments/{segment_id}/split",
          {
            params: {
              path: { transcript_id: transcriptId, segment_id: segmentId },
            },
            body,
          },
        ),
      ),
    onSuccess: (transcript) => {
      queryClient.setQueryData(transcriptKey(transcriptId), transcript);
      queryClient.removeQueries({ queryKey: transcriptWordsKey(transcriptId) });
    },
    onError: (error) => {
      if (error instanceof ApiError && error.code === "transcript_changed") {
        void queryClient.invalidateQueries({
          queryKey: transcriptWordsKey(transcriptId),
        });
      }
    },
  });
}
