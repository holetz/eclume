-- 044_segment_split — splitting a segment in the transcript editor (holetz/eclume#475).
--
-- `POST /transcripts/{id}/segments/{segment_id}/split` updates the segment into the first part and
-- inserts the second one, so `eclume_app` needs `INSERT` beside the `SELECT` (001) and `UPDATE` (003)
-- it already has. The owner policy `segments_own` (008) bounds the insert: the new row carries the
-- segment's `owner_id`. Rules in docs/standards/code/server-nucleo.md.

GRANT INSERT ON segments TO eclume_app;
