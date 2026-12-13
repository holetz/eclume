-- 047_auto_collection_ids — remember which collections the agent added to a recording
-- (holetz/eclume#599).
--
-- `fill_fields` re-runs on every retranscription. It used to drop every eligible collection from the list
-- on a re-run, including one the user picked at upload. `recordings.auto_collection_ids` holds only the
-- collections the agent itself added, so a re-run removes just those. Internal: the API does not expose it.
-- NULL: the agent added nothing yet, or the row predates this column (a re-run only adds).

ALTER TABLE recordings
    ADD COLUMN auto_collection_ids uuid[];
