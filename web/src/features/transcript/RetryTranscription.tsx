import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";
import { useTranslation } from "react-i18next";
import { i18n } from "../../i18n";
import type { Schemas } from "../../api/client";
import { api } from "../../api/client";
import { SPEAKERS_MAX } from "../../api/limits";
import { ApiError, errorMessage, unwrap } from "../../api/problem";
import { ConfirmDialog } from "../../app/ConfirmDialog";
import { AUTO_LANGUAGE } from "../../lib/languages";
import { LanguageSelect } from "../../shared/LanguageSelect";
import { recordingKey } from "./queries";

type Recording = Schemas["Recording"];
type RetranscribeBody = Schemas["RetranscribeRequest"];

/** Retranscribe (one revision up), with the requested language or the recording's. */
function useRetranscribe(recording: Recording) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body?: RetranscribeBody) =>
      unwrap(
        api.POST("/api/v1/recordings/{recording_id}/retranscribe", {
          params: { path: { recording_id: recording.id } },
          ...(body && Object.keys(body).length > 0 ? { body } : {}),
        }),
      ),
    onSuccess: (updated) => {
      queryClient.setQueryData(recordingKey(recording.id), updated);
      void queryClient.invalidateQueries({ queryKey: ["recordings"] });
    },
  });
}

/** The duplicate-request 409 put into words; the rest through `errorMessage`. */
function retranscribeError(error: unknown): string {
  return error instanceof ApiError && error.status === 409
    ? i18n.t("transcript:retry.busy")
    : errorMessage(error);
}

/** A filled speaker count must be an integer 1..SPEAKERS_MAX, and the minimum cannot exceed the maximum. */
function speakerCountsError(min: string, max: string) {
  const counts = [min, max].filter((value) => value !== "").map(Number);
  if (counts.some((n) => !Number.isInteger(n) || n < 1 || n > SPEAKERS_MAX)) {
    return "retry.speakersRange" as const;
  }
  if (min !== "" && max !== "" && Number(min) > Number(max)) return "retry.speakersOrder" as const;
  return null;
}

/**
 * Retry the transcription that failed (retranscribe, one revision up). Every recording the account
 * sees is its own (the contract's `owner` is obsolete); the transient failure (lost worker, vanished job,
 * lack of VRAM) is stated as such, and a 403/404 from the route shows through `errorMessage`.
 */
export function RetryTranscription({ recording }: { recording: Recording }) {
  const { t } = useTranslation(["transcript", "common"]);
  const retry = useRetranscribe(recording);

  if (recording.status !== "failed" || recording.audio_deleted_at) return null;
  const cancelled = recording.job?.error?.code === "cancelled";
  const retryable = recording.job?.error?.retryable === true;
  return (
    <div role="group" aria-label={t("retry.label")}>
      <p className="text-muted">
        {cancelled
          ? t("retry.cancelled")
          : retryable
            ? t("retry.transient")
            : t("retry.again")}
      </p>
      <button
        type="button"
        className="btn btn-secondary"
        disabled={retry.isPending}
        onClick={() => retry.mutate()}
      >
        {retry.isPending
          ? t("retry.queueing")
          : cancelled
            ? t("retry.transcribeAgain")
            : t("common:retry")}
      </button>
      {retry.isError && (
        <p className="alert alert-error" role="alert">
          {retranscribeError(retry.error)}
        </p>
      )}
    </div>
  );
}

/**
 * Transcrever de novo em…: the owner picks the language at any time (with no open job), and the
 * confirmation says what changes in the new revision.
 */
export function RetranscribeAction({ recording }: { recording: Recording }) {
  const { t } = useTranslation("transcript");
  const id = useId();
  const [open, setOpen] = useState(false);
  const [language, setLanguage] = useState(
    () => recording.language?.split("-", 1)[0] ?? AUTO_LANGUAGE,
  );
  const [minSpeakers, setMinSpeakers] = useState("");
  const [maxSpeakers, setMaxSpeakers] = useState("");
  const retranscribe = useRetranscribe(recording);
  const speakersError = speakerCountsError(minSpeakers, maxSpeakers);

  if (
    (recording.status !== "transcribed" && recording.status !== "failed") ||
    recording.audio_deleted_at
  )
    return null;
  return (
    <>
      <button
        type="button"
        className="btn btn-secondary"
        onClick={() => setOpen(true)}
      >
        {t("retry.transcribeAgainIn")}
      </button>
      {open && (
        <ConfirmDialog
          title={t("retry.confirmTitle")}
          confirmLabel={t("retry.transcribeAgain")}
          busy={retranscribe.isPending}
          onCancel={() => setOpen(false)}
          onConfirm={() => {
            if (speakersError) return;
            retranscribe.mutate(
              {
                ...(language ? { language } : {}),
                ...(minSpeakers ? { min_speakers: Number(minSpeakers) } : {}),
                ...(maxSpeakers ? { max_speakers: Number(maxSpeakers) } : {}),
              },
              { onSuccess: () => setOpen(false) },
            );
          }}
        >
          <div className="field">
            <label htmlFor={id}>{t("retry.language")}</label>
            <LanguageSelect
              id={id}
              value={language}
              onChange={setLanguage}
              disabled={retranscribe.isPending}
            />
          </div>
          <div className="field">
            <label htmlFor={`${id}-min`}>{t("retry.minSpeakers")}</label>
            <input
              id={`${id}-min`}
              className="input"
              type="number"
              min={1}
              max={SPEAKERS_MAX}
              step={1}
              value={minSpeakers}
              onChange={(e) => setMinSpeakers(e.target.value)}
              disabled={retranscribe.isPending}
            />
          </div>
          <div className="field">
            <label htmlFor={`${id}-max`}>{t("retry.maxSpeakers")}</label>
            <input
              id={`${id}-max`}
              className="input"
              type="number"
              min={1}
              max={SPEAKERS_MAX}
              step={1}
              value={maxSpeakers}
              onChange={(e) => setMaxSpeakers(e.target.value)}
              disabled={retranscribe.isPending}
            />
            <span className="field-hint">{t("retry.speakersHint")}</span>
          </div>
          {speakersError && (
            <p className="alert alert-error" role="alert">
              {t(speakersError, { max: SPEAKERS_MAX })}
            </p>
          )}
          <p>{t("retry.text")}</p>
          {retranscribe.isError && (
            <p className="alert alert-error" role="alert">
              {retranscribeError(retranscribe.error)}
            </p>
          )}
        </ConfirmDialog>
      )}
    </>
  );
}

/**
 * In place of the player and the transcribe-again actions when retention deleted the audio: the
 * transcript, the summary and the chat remain, and the notice says what ceased to exist.
 */
export function AudioDeletedNotice() {
  const { t } = useTranslation("transcript");
  return (
    <p className="alert alert-warning" role="status">
      {t("retry.audioDeleted")}
    </p>
  );
}
