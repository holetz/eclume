-- 041_asr_decoding — the ASR decoding mode of meeting jobs (holetz/eclume#471).
--
-- `platform_settings.asr.decoding` is `batched` (one beam pass per VAD chunk, today's behaviour) or
-- `sequential` (faster-whisper's own `transcribe` on the same resident model, with temperature fallback
-- and the compression-ratio, log-prob and no-speech checks). Batched stays the default; the admin
-- switches it at Admin › Transcription. `asr` has no column default: migration 008's INSERT seeds it.
-- Contract in docs/standards/api/jobs-transcricao.md; validation in docs/standards/code/server-admin.md.

UPDATE platform_settings
SET asr = asr || '{"decoding": "batched"}'::jsonb
WHERE NOT asr ? 'decoding';
