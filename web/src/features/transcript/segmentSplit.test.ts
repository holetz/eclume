import { QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { afterEach, describe, expect, it } from "vitest";
import { vi } from "vitest";
import { createQueryClient } from "../../app/queryClient";
import { fixtures } from "../../test/fixtures";
import { mockFetch, problem } from "../../test/http";
import { transcriptKey } from "./queries";
import {
  splitBoundaries,
  splitPreview,
  transcriptWordsKey,
  useSegmentSplit,
  useTranscriptWords,
  type Word,
} from "./segmentSplit";
import type { Segment } from "./segments";

const word = (
  text: string,
  start: number | null,
  end: number | null,
): Word => ({ text, start_ms: start, end_ms: end });

const SEGMENT: Segment = {
  id: "seg-x",
  speaker_id: "S1",
  start_ms: 1000,
  end_ms: 5000,
  text: "alpha beta gamma delta",
  words: [
    word("alpha", 1100, 1500),
    word("beta", 1600, 2000),
    word("gamma", 3000, 3500),
    word("delta", 3600, 4800),
  ],
};

afterEach(() => vi.unstubAllGlobals());

describe("splitPreview", () => {
  it("splits the text at the word and takes the inner times from the words", () => {
    expect(splitPreview(SEGMENT, 2)).toEqual([
      { text: "alpha beta", start_ms: 1000, end_ms: 2000 },
      { text: "gamma delta", start_ms: 3000, end_ms: 5000 },
    ]);
  });

  it("skips words without times when placing a boundary", () => {
    const segment = {
      ...SEGMENT,
      words: [
        word("one", 1100, 1400),
        word("2", null, null),
        word("four", 4000, 4500),
      ],
    };
    expect(
      splitPreview(segment, 2)?.map((part) => [part.start_ms, part.end_ms]),
    ).toEqual([
      [1000, 1400],
      [4000, 5000],
    ]);
    expect(splitPreview(segment, 1)?.[0].text).toBe("one");
  });

  it("refuses what the server refuses", () => {
    expect(splitPreview(SEGMENT, 0)).toBeNull();
    expect(splitPreview(SEGMENT, 4)).toBeNull();
    expect(splitPreview({ ...SEGMENT, words: undefined }, 1)).toBeNull();
    const untimed = {
      ...SEGMENT,
      words: [word("one", 1100, 1400), word("2", null, null)],
    };
    expect(splitPreview(untimed, 1)).toBeNull();
  });
});

describe("splitBoundaries", () => {
  it("offers every inner word with a timed word on each side", () => {
    expect(splitBoundaries(SEGMENT)).toEqual([1, 2, 3]);
    expect(
      splitBoundaries({
        ...SEGMENT,
        words: [
          word("one", 1100, 1400),
          word("2", null, null),
          word("three", null, null),
        ],
      }),
    ).toEqual([]);
    expect(splitBoundaries({ ...SEGMENT, words: undefined })).toEqual([]);
  });
});

describe("the split queries", () => {
  function setup(routes: Parameters<typeof mockFetch>[0]) {
    const http = mockFetch(routes);
    const client = createQueryClient({ retry: false });
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client }, children);
    return { http, client, wrapper };
  }

  it("reads the transcript with words under its own key", async () => {
    const { http, client, wrapper } = setup({
      "GET /api/v1/transcripts/:id": () => fixtures.transcript(),
    });
    const id = fixtures.transcript().id;
    const { result } = renderHook(() => useTranscriptWords(id), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(new URL(http.calls[0].url).searchParams.get("include")).toBe(
      "words",
    );
    expect(client.getQueryData(transcriptKey(id))).toBeUndefined();
    expect(result.current.data?.segments[0].words?.length).toBeGreaterThan(0);
  });

  it("writes the returned transcript into the list cache", async () => {
    const transcript = fixtures.transcript();
    const after = { ...transcript, revision: transcript.revision + 1 };
    const { http, client, wrapper } = setup({
      "POST /api/v1/transcripts/:id/segments/:segment/split": () => after,
    });
    client.setQueryData(transcriptKey(transcript.id), transcript);
    const { result } = renderHook(
      () => useSegmentSplit(transcript.id, "seg-0001"),
      { wrapper },
    );
    result.current.mutate({
      base_revision: transcript.revision,
      at_word: 3,
      second_speaker_id: "S2",
    });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(await http.calls[0].json()).toEqual({
      base_revision: transcript.revision,
      at_word: 3,
      second_speaker_id: "S2",
    });
    expect(client.getQueryData(transcriptKey(transcript.id))).toEqual(after);
  });

  it("reads the words again on 409 transcript_changed", async () => {
    const transcript = fixtures.transcript();
    const { client, wrapper } = setup({
      "POST /api/v1/transcripts/:id/segments/:segment/split": () =>
        problem("transcript_changed", 409),
    });
    client.setQueryData(transcriptWordsKey(transcript.id), transcript);
    const { result } = renderHook(
      () => useSegmentSplit(transcript.id, "seg-0001"),
      { wrapper },
    );
    result.current.mutate({ base_revision: 1, at_word: 3 });
    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(
      client.getQueryState(transcriptWordsKey(transcript.id))?.isInvalidated,
    ).toBe(true);
  });
});
