-- 049_meeting_names — what a person decided about the names a meeting track gave (holetz/eclume#808).
--
-- A name a person refused is neither suggested nor linked in the recording again. It is kept by name on the
-- recording, which outlives its transcriptions, where speaker ids do not. `name_source` says a speaker's
-- person or label came from a meeting track, so the screen can say so and an unlink refuses it.

ALTER TABLE recordings ADD COLUMN refused_meeting_names text[] NOT NULL DEFAULT '{}';
ALTER TABLE speakers ADD COLUMN name_source text CHECK (name_source IN ('meeting'));
