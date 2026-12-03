-- 038_transcription_job_charge — the GPU minutes quota charges speech, not raw audio (holetz/eclume#438).
--
-- `charged_ms` is the job's settled charge, written on the terminal transition: the union of the
-- ingested segments' intervals when it succeeds, `0` when it fails. NULL while the job is open (or was
-- cancelled): the quota then falls back to `recordings.duration_ms`, the estimate the dispatch used.
-- No backfill: rows older than the 24 h window never count. Rules in docs/standards/code/server-nucleo.md.

ALTER TABLE transcription_jobs ADD COLUMN charged_ms bigint CHECK (charged_ms >= 0);
