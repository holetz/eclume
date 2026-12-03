-- 039_compact_silence — preprocessing step that compacts the long silences inside the audio (holetz/eclume#439).
--
-- `platform_settings.preprocessing.compact_silence` runs after `trim_silence` on the GPU worker: every
-- silence of at least `min_silence_s` below `threshold_db` (measured after loudnorm) is cut down to
-- `keep_s` on each side, and the worker maps the time marks back to the original audio. Enabled by
-- default. Contract in docs/standards/api/jobs-transcricao.md; ranges in docs/standards/code/server-admin.md.

UPDATE platform_settings
SET preprocessing = preprocessing
    || '{"compact_silence": {"enabled": true, "threshold_db": -40, "min_silence_s": 3, "keep_s": 0.5}}'::jsonb
WHERE NOT preprocessing ? 'compact_silence';

ALTER TABLE platform_settings
    ALTER COLUMN preprocessing SET DEFAULT
        '{"denoise": {"enabled": true, "method": "rnnoise", "strength": 0.6},
          "loudnorm": {"enabled": true, "target_lufs": -16, "true_peak_db": -1.5, "lra": 11},
          "trim_silence": {"enabled": true, "min_silence_s": 3, "threshold_db": -50},
          "compact_silence": {"enabled": true, "threshold_db": -40, "min_silence_s": 3, "keep_s": 0.5},
          "split_channels": {"enabled": false}}'::jsonb;
