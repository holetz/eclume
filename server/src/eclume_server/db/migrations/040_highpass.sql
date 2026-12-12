-- 040_highpass — preprocessing step that high-passes the audio before noise reduction (holetz/eclume#474).
--
-- `platform_settings.preprocessing.highpass` runs on the GPU worker right after the 48 kHz resample and
-- before noise reduction: a 2-pole filter that removes rumble and handling noise below `frequency_hz`
-- (60-120 Hz; 80, kept over 100 by the A/B on the noisy set). Enabled by default; a worker that does not
-- find the key skips the step. Contract in docs/standards/api/jobs-transcricao.md; ranges in
-- docs/standards/code/server-admin.md.

UPDATE platform_settings
SET preprocessing = preprocessing
    || '{"highpass": {"enabled": true, "frequency_hz": 80}}'::jsonb
WHERE NOT preprocessing ? 'highpass';

ALTER TABLE platform_settings
    ALTER COLUMN preprocessing SET DEFAULT
        '{"highpass": {"enabled": true, "frequency_hz": 80},
          "denoise": {"enabled": true, "method": "rnnoise", "strength": 0.6},
          "loudnorm": {"enabled": true, "target_lufs": -16, "true_peak_db": -1.5, "lra": 11},
          "trim_silence": {"enabled": true, "min_silence_s": 3, "threshold_db": -50},
          "compact_silence": {"enabled": true, "threshold_db": -40, "min_silence_s": 3, "keep_s": 0.5},
          "split_channels": {"enabled": false}}'::jsonb;
