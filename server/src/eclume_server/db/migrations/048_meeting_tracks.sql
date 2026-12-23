-- 048_meeting_tracks — what the call page knows about a meeting (holetz/eclume#805).
--
-- The client names the track (`id`, unique per account) and sends the caption turns in parts, so every
-- call may be resent. A closed track is matched to a recording by time; a track with no recording is
-- purged after a few days. Rules in docs/standards/code/server-nucleo.md.

CREATE TABLE meeting_tracks (
    owner_id          uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    id                uuid NOT NULL,
    platform          text NOT NULL CHECK (platform IN ('teams', 'meet')),
    title             text,
    started_at        timestamptz NOT NULL,
    ended_at          timestamptz,
    declared_parts    integer,
    recording_id      uuid REFERENCES recordings (id) ON DELETE CASCADE,
    title_applied     boolean NOT NULL DEFAULT false,
    -- The transcription revision the track's names were applied to, and what came of them.
    applied_revision  integer,
    speakers          jsonb NOT NULL DEFAULT '[]',
    -- How late the captions are against the matched recording's audio.
    delay_ms          integer NOT NULL DEFAULT 0,
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, id)
);
CREATE INDEX meeting_tracks_recording_idx ON meeting_tracks (recording_id);
CREATE INDEX meeting_tracks_unmatched_idx ON meeting_tracks (updated_at) WHERE recording_id IS NULL;

CREATE TABLE meeting_track_parts (
    owner_id    uuid NOT NULL,
    track_id    uuid NOT NULL,
    number      integer NOT NULL CHECK (number >= 1),
    turns       jsonb NOT NULL,
    turn_count  integer NOT NULL,
    PRIMARY KEY (owner_id, track_id, number),
    FOREIGN KEY (owner_id, track_id) REFERENCES meeting_tracks (owner_id, id) ON DELETE CASCADE
);

-- The people the user took off a speaker of the recording: a track never links them there again, however
-- many times the recording is transcribed.
ALTER TABLE recordings ADD COLUMN unlinked_person_ids uuid[] NOT NULL DEFAULT '{}';

ALTER TABLE meeting_tracks ENABLE ROW LEVEL SECURITY;
ALTER TABLE meeting_tracks FORCE ROW LEVEL SECURITY;
CREATE POLICY meeting_tracks_own ON meeting_tracks
    USING (owner_id = eclume_user()) WITH CHECK (owner_id = eclume_user());
ALTER TABLE meeting_track_parts ENABLE ROW LEVEL SECURITY;
ALTER TABLE meeting_track_parts FORCE ROW LEVEL SECURITY;
CREATE POLICY meeting_track_parts_own ON meeting_track_parts
    USING (owner_id = eclume_user()) WITH CHECK (owner_id = eclume_user());

GRANT SELECT, INSERT, UPDATE, DELETE ON meeting_tracks, meeting_track_parts TO eclume_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON meeting_tracks, meeting_track_parts TO eclume_server;
