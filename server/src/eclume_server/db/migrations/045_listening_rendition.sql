-- 045_listening_rendition — the listening rendition beside the original (holetz/eclume#481).
--
-- `recordings.listening_audio_key` is the bucket key of the revision's listening rendition
-- (`recordings/{id}/r{revision}/listening.ogg`), set on ingest when the worker rendered one and null
-- otherwise. The audio retention purge nulls it together with `audio_key`, so a purged recording
-- never keeps a rendition: the CHECK below holds that. Rules in docs/standards/code/server-nucleo.md.

ALTER TABLE recordings
    ADD COLUMN listening_audio_key text,
    ADD CONSTRAINT recordings_listening_deleted_consistent
        CHECK (audio_deleted_at IS NULL OR listening_audio_key IS NULL);
