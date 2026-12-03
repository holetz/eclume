-- 037_dictation — dictation templates and the `dictation` provider purpose (holetz/eclume#433).
--
-- A template is an instruction that rewrites dictated text. Only the templates are stored: neither the
-- audio nor the text of a dictation reaches the database. `users.dictation_seeded_at` marks the account
-- that already received the default templates, so deleting them does not bring them back. The provider
-- that holds `summaries` also gets `dictation`, so a configured installation rewrites without a visit
-- to the admin. Rules in docs/standards/api/dictation.md.

CREATE TABLE dictation_templates (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id     uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    name         text NOT NULL CHECK (name <> '' AND char_length(name) <= 80),
    instruction  text NOT NULL CHECK (instruction <> '' AND char_length(instruction) <= 4000),
    shortcut     integer CHECK (shortcut BETWEEN 2 AND 9),
    position     integer NOT NULL CHECK (position BETWEEN 0 AND 10000),
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX dictation_templates_shortcut_idx ON dictation_templates (owner_id, shortcut)
    WHERE shortcut IS NOT NULL;
CREATE INDEX dictation_templates_owner_idx ON dictation_templates (owner_id, position, created_at);

ALTER TABLE dictation_templates ENABLE ROW LEVEL SECURITY;
ALTER TABLE dictation_templates FORCE ROW LEVEL SECURITY;
CREATE POLICY dictation_templates_own ON dictation_templates
    USING (owner_id = eclume_user()) WITH CHECK (owner_id = eclume_user());

GRANT SELECT, INSERT, UPDATE, DELETE ON dictation_templates TO eclume_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON dictation_templates TO eclume_server;

ALTER TABLE users ADD COLUMN dictation_seeded_at timestamptz;

ALTER TABLE agent_providers
    DROP CONSTRAINT agent_providers_used_for_check,
    ADD CONSTRAINT agent_providers_used_for_check
        CHECK (used_for <@ ARRAY['summaries', 'fields', 'chat', 'agenda_detection', 'dictation']);

UPDATE agent_providers SET used_for = array_append(used_for, 'dictation') WHERE 'summaries' = ANY (used_for);
