-- 036_recording_splits — splitting a recording after the fact (holetz/eclume#402).
--
-- One row per split request. `recording_id` is the original recording without a foreign key: the split
-- deletes it on success and the row must still answer `GET /recording-splits/{id}`. The parts' ids are
-- chosen when the split is created (`part_ids`), so a retried job writes the same objects and inserts the
-- same rows. At most one open split per recording. Rules in docs/standards/code/server-nucleo.md.

CREATE TABLE recording_splits (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id       uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    recording_id   uuid NOT NULL,
    at_ms          bigint NOT NULL CHECK (at_ms >= 0),
    discard_after  boolean NOT NULL DEFAULT false,
    part_ids       uuid[] NOT NULL,
    state          text NOT NULL DEFAULT 'queued' CHECK (state IN ('queued', 'running', 'done', 'failed')),
    error_code     text,
    error_message  text,
    created_at     timestamptz NOT NULL DEFAULT now(),
    started_at     timestamptz,
    finished_at    timestamptz
);
CREATE UNIQUE INDEX recording_splits_one_open_idx ON recording_splits (recording_id)
    WHERE state IN ('queued', 'running');
CREATE INDEX recording_splits_owner_idx ON recording_splits (owner_id, created_at);

ALTER TABLE recording_splits ENABLE ROW LEVEL SECURITY;
ALTER TABLE recording_splits FORCE ROW LEVEL SECURITY;
CREATE POLICY recording_splits_own ON recording_splits
    USING (owner_id = eclume_user()) WITH CHECK (owner_id = eclume_user());

-- The API creates the split and fails a stalled one; the CPU worker (connection role) runs it.
GRANT SELECT, INSERT, UPDATE ON recording_splits TO eclume_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON recording_splits TO eclume_server;
