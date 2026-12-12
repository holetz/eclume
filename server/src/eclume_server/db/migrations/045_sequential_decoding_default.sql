-- 045_sequential_decoding_default — sequential decoding with the people-name hints off is the platform default
-- (holetz/eclume#493).
--
-- Batched decoding loops and drops quiet speech, and sequential decoding with `auto` turns on the people-name
-- hints, which invent names. `platform_settings` records no per-key provenance, so the pair the platform
-- shipped (`decoding: batched` with `people_hotwords: auto`, or either key absent) is the only signature of an
-- admin who never chose: those rows move to `sequential` with `off`. Every other combination is the admin's
-- choice and is kept. A new installation runs 008, 041, 042 and then this one, so it starts at the new default.
-- Contract in docs/standards/api/jobs-transcricao.md; validation in docs/standards/code/server-admin.md.

UPDATE platform_settings
SET asr = asr || '{"decoding": "sequential", "people_hotwords": "off"}'::jsonb
WHERE coalesce(asr ->> 'decoding', 'batched') = 'batched'
  AND coalesce(asr ->> 'people_hotwords', 'auto') = 'auto';
