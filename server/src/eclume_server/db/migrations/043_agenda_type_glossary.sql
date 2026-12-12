-- 043_agenda_type_glossary — each agenda type gains a glossary of proper nouns (holetz/eclume#473).
--
-- Once a recording's type is settled, the server rewrites the capitalized words of its transcript that
-- closely resemble a term of the type's glossary or one of the account's people names (proper-noun
-- correction). The glossary never reaches the decoder. Both tables gain the column, as in migration 021,
-- and a new account copies the default types' glossaries with the rest of each type. The column is
-- owner-scoped like the rest of the row: RLS and grants are unchanged. Patterns in
-- docs/standards/code/processamento-automatico.md.

ALTER TABLE agenda_types ADD COLUMN glossary text[] NOT NULL DEFAULT '{}';
ALTER TABLE default_agenda_types ADD COLUMN glossary text[] NOT NULL DEFAULT '{}';

-- The definition of 023, with `glossary` copied from the default types.
CREATE OR REPLACE FUNCTION eclume_seed_user_defaults(target uuid) RETURNS void
    LANGUAGE plpgsql
    AS $$
BEGIN
    INSERT INTO agenda_types (owner_id, name, position, title_pattern, identify, default_tags,
                              summary_instructions, title_instructions, glossary, from_default_id)
    SELECT target, d.name, d.position, d.title_pattern, d.identify, d.default_tags, d.summary_instructions,
           d.title_instructions, d.glossary, d.id
    FROM default_agenda_types d
    WHERE d.include_for_new_users
    ON CONFLICT (owner_id, name) DO NOTHING;
    PERFORM eclume_seed_builtin_fields(target);
    PERFORM eclume_seed_fallback_type(target);
    INSERT INTO tags (owner_id, name)
    SELECT target, min(u.tag)
    FROM agenda_types a, unnest(a.default_tags) AS u(tag)
    WHERE a.owner_id = target
    GROUP BY lower(eclume_unaccent(u.tag))
    ON CONFLICT DO NOTHING;
END
$$;
