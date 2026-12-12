-- 042_people_hotwords — the account's people names as decoder hotwords, behind a switch (holetz/eclume#473).
--
-- `platform_settings.asr.people_hotwords` is `auto`, `on` or `off`. `on` sends the names as `hotwords` (the
-- behaviour before this migration), `off` never does, and `auto` sends them only when the configured decoding
-- re-decodes a chunk whose output collapses (`asr.decoding = sequential`, #471). `auto` is the default; the
-- admin switches it at Admin › Transcription. `asr` has no column default: migration 008's INSERT seeds it.
-- Contract in docs/standards/api/jobs-transcricao.md; validation in docs/standards/code/server-admin.md.

UPDATE platform_settings
SET asr = asr || '{"people_hotwords": "auto"}'::jsonb
WHERE NOT asr ? 'people_hotwords';
