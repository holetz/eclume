"""Migration 050: the failures stored with the words of a client or of the system get a text of ours."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from eclume_server.db.migrate import MIGRATIONS
from eclume_server_testing.harness import run

if TYPE_CHECKING:
    from eclume_server_testing.harness import Services

TEXTS = ("summaries", "pipeline_steps", "summary_chat_messages", "transcription_jobs", "recording_splits")
DOCUMENTS = ("agent_messages", "agent_actions")
MARK = "made-up-0123"
CONNECTION = "The connection to the service failed."
COMMAND = "The command of the service did not run."
MESSAGES = {
    f"Sem conexão com DeepSeek: anything {MARK}\n": CONNECTION,
    "Sem conexão com a API da Anthropic: Connection error.": CONNECTION,
    "falha na diarização: Illegal header value": CONNECTION,
    "claude -p falhou: invalid header value.": CONNECTION,
    f"Não foi possível executar claude: [Errno 2] {MARK}": COMMAND,
    # Of ours, or of what the provider answered.
    "Local não respondeu em 600 s.": "Local não respondeu em 600 s.",
    "Local respondeu 503: busy": "Local respondeu 503: busy",
    "No connection to Local: it refused the connection.": "No connection to Local: it refused the connection.",
}


def test_every_place_that_stores_a_failure(services: Services):
    """The statements of the file, over empty copies of the tables that take their names in this transaction."""
    statement = (MIGRATIONS / "050_failure_messages.sql").read_text(encoding="utf-8")

    async def go(conn: Any) -> dict[str, list[Any]]:  # noqa: ANN401
        for table, column in [*((name, "error_message") for name in TEXTS), *((name, "error") for name in DOCUMENTS)]:
            copy = f"CREATE TEMP TABLE {table} ON COMMIT DROP AS SELECT 0 AS position, {column} FROM public.{table}"  # noqa: S608 — names of this file
            await conn.execute(text(f"{copy} WHERE false"))
            value = (
                "jsonb_build_object('code', 'x', 'message', CAST(:message AS text))"
                if column == "error"
                else ":message"
            )
            insert = text(f"INSERT INTO {table} VALUES (:position, {value}), (-1, NULL)")  # noqa: S608
            for position, message in enumerate(MESSAGES):
                await conn.execute(insert, {"position": position, "message": message})
        for _ in range(2):  # the second run finds nothing
            await conn.exec_driver_sql(statement)
        found = {}
        for table in (*TEXTS, *DOCUMENTS):
            column = "error_message" if table in TEXTS else "error"
            rows = await conn.execute(text(f"SELECT {column} FROM {table} WHERE position >= 0 ORDER BY position"))  # noqa: S608
            found[table] = list(rows.scalars())
        return found

    found = run(services.sql(go))
    ours = list(MESSAGES.values())
    assert found == {
        **dict.fromkeys(TEXTS, ours),
        **{table: [{"code": "x", "message": message} for message in ours] for table in DOCUMENTS},
    }
