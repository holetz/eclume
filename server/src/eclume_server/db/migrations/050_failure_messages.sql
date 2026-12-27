-- 050_failure_messages — the stored failures that carry the words of an HTTP client or of the system get ours (spec 938).
--
-- Since the same version a failed connection, or a command that does not start, is told in words of ours
-- (`agents/failures.py`). What was stored before is recognised by the fixed words around the text of the other side
-- and replaced whole; the code of the failure stays. No other column is read, and a database with none changes
-- nothing. Data only: the server of the version before runs on it. Rule in docs/standards/code/server-nucleo.md, Logs.

DO $$
DECLARE
    connection constant text := 'The connection to the service failed.';
    command constant text := 'The command of the service did not run.';
    place text;
BEGIN
    FOREACH place IN ARRAY ARRAY[
        'summaries', 'pipeline_steps', 'summary_chat_messages', 'transcription_jobs', 'recording_splits'
    ] LOOP
        EXECUTE format(
            'UPDATE %I SET error_message = CASE WHEN error_message LIKE $1 THEN $2 ELSE $3 END'
            ' WHERE error_message LIKE $1 OR error_message LIKE $4 OR error_message ILIKE $5',
            place
        ) USING 'Não foi possível executar %: %', command, connection, 'Sem conexão com %: %', '%header value%';
    END LOOP;
    FOREACH place IN ARRAY ARRAY['agent_messages', 'agent_actions'] LOOP
        EXECUTE format(
            'UPDATE %I SET error = jsonb_set(error, ''{message}'','
            ' to_jsonb(CASE WHEN error ->> ''message'' LIKE $1 THEN $2 ELSE $3 END))'
            ' WHERE error ->> ''message'' LIKE $1 OR error ->> ''message'' LIKE $4 OR error ->> ''message'' ILIKE $5',
            place
        ) USING 'Não foi possível executar %: %', command, connection, 'Sem conexão com %: %', '%header value%';
    END LOOP;
END
$$;
