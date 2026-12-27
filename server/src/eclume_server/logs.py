"""What the server writes in the log: the shared JSON lines, with exceptions described and never quoted.

The text of an exception may quote what was being stored: SQLAlchemy adds the parameters, asyncpg the argument it
could not encode, Postgres the row in its DETAIL and sometimes the value in its message, pydantic the input. So no
text of an exception is written, whoever wrote it. Its class, files and lines are, and the facts that `_FACTS`
takes from the attributes known to be safe. Every process of the server configures its log here
(docs/standards/code/server-nucleo.md `§Logs`).
"""

from __future__ import annotations

import contextlib
import errno
import logging
import re
import sys
import threading
import traceback
from collections.abc import Mapping
from datetime import date, timedelta
from pathlib import PurePath
from typing import TYPE_CHECKING, Any
from uuid import UUID

from eclume_engines.logs import JsonFormatter
from eclume_engines.logs import configure_logs as configure_shared_logs

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from types import TracebackType
    from typing import TextIO

log = logging.getLogger("eclume_server.logs")

WITHHELD = "…"
_STATEMENT_LIMIT = 2_000
# As many members of an exception group as Python itself prints.
_GROUP_LIMIT = 15
# Loggers whose messages are templates of code known here. Any other may carry the text of an exception inside its
# message, as asyncio does.
_TEMPLATES = frozenset({"eclume_server", "eclume_engines", "uvicorn", "arq"})
_PLAIN = (bool, int, float, UUID, date, timedelta, PurePath, type(None))
# arq logs the `repr` of a job's arguments and result, and `repr` puts a quote or a bracket around any text.
_ARQ_TEXT = re.compile(r"[\w.:,=\- ]*")

_SQLSTATE = re.compile(r"[0-9A-Z]{5}")
_CODE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
_ERRNO = re.compile(r"\[Errno (-?\d{1,5})\]")
_ARGUMENT = re.compile(r"invalid input for query argument (\$\d{1,5}):")
# What may hold a value inside a statement, and the comments and quoted names where a quote opens nothing. The last
# line is what opens and is not closed, or a comment inside another: the rest of the statement goes with it.
_SQL = re.compile(
    r"""(?P<kept>"[^"]*") | --[^\n]* | /\*(?:(?!/\*).)*?\*/
    | (?<!\w)[eE]'(?:[^'\\]|\\.|'')*' | '(?:[^']|'')*' | \$(?P<tag>(?:[^\W\d]\w*)?)\$.*?\$(?P=tag)\$
    | (?:'|"|/\*|\$(?:[^\W\d]\w*)?\$).*""",
    re.DOTALL | re.VERBOSE,
)


def _statement(sql: str) -> str:
    """The statement with its placeholders, without the literals and comments written into it."""
    shape = _SQL.sub(lambda found: found["kept"] or (" " if found[0][0] in "-/" else f"'{WITHHELD}'"), sql)
    return " ".join(shape.split())[:_STATEMENT_LIMIT]


def _asyncpg(exc: BaseException) -> dict[str, Any]:
    argument = _ARGUMENT.match(str(exc))  # what it could not encode is quoted after the number
    return {
        "sqlstate": _matching(_SQLSTATE, getattr(exc, "sqlstate", None)),
        "constraint": getattr(exc, "constraint_name", None),
        "table": getattr(exc, "table_name", None),
        "column": getattr(exc, "column_name", None),
        "position": getattr(exc, "position", None),
        "argument": argument and argument[1],
    }


def _sqlalchemy(exc: Any) -> dict[str, Any]:  # noqa: ANN401 — an error of SQLAlchemy, read by its attributes
    driver = getattr(exc.orig, "__cause__", None) or exc.orig
    facts = {} if driver is None else {"driver": _name(driver), **_facts(driver)}
    return {**facts, "statement": None if exc.statement is None else _statement(exc.statement)}


def _ours(exc: BaseException) -> dict[str, Any]:
    status = getattr(exc, "status_code", None)
    return {
        "status": status if isinstance(status, int) else None,
        "code": _matching(_CODE, getattr(exc, "code", None)),
    }


def _system(exc: OSError) -> dict[str, Any]:
    # asyncio joins the failures of the addresses of one host in a text, with no `errno` of its own.
    numbers = [exc.errno] if isinstance(exc.errno, int) else [int(found) for found in _ERRNO.findall(str(exc))]
    return {"errno": ",".join(errno.errorcode.get(number, str(number)) for number in numbers) or None}


def _redis(exc: BaseException) -> dict[str, Any]:
    behind = exc.__cause__ or exc.__context__
    return _system(behind) if isinstance(behind, OSError) else {}


def _s3(exc: Any) -> dict[str, Any]:  # noqa: ANN401 — idem, of botocore
    status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return {
        "operation": _matching(_CODE, exc.operation_name),
        "code": _matching(_CODE, exc.response.get("Error", {}).get("Code")),
        "status": status if isinstance(status, int) else None,
    }


def _validation(exc: Any) -> dict[str, Any]:  # noqa: ANN401 — idem, of pydantic
    errors = exc.errors(include_url=False, include_context=False, include_input=False)
    facts = {"model": _matching(_CODE, exc.title), "errors": ",".join(sorted({error["type"] for error in errors}))}
    if exc.title == "Settings":  # the names are ours only here: elsewhere a key of the input may be one
        facts["fields"] = ",".join(sorted({str(error["loc"][0]) for error in errors if error["loc"]}))
    return facts


# By the full name of the class, so that a light process does not import a library to describe its errors.
_FACTS: dict[str, Callable[[Any], dict[str, Any]]] = {
    "sqlalchemy.exc.StatementError": _sqlalchemy,
    "asyncpg.exceptions._base.PostgresMessage": _asyncpg,
    "asyncpg.exceptions._base.InterfaceError": _asyncpg,
    "redis.exceptions.ConnectionError": _redis,
    "botocore.exceptions.ClientError": _s3,
    "pydantic_core._pydantic_core.ValidationError": _validation,
    "OSError": _system,
}


def _matching(shape: re.Pattern[str], value: object) -> str | None:
    return value if isinstance(value, str) and shape.fullmatch(value) else None


def _class_name(cls: type) -> str:
    return cls.__qualname__ if cls.__module__ == "builtins" else f"{cls.__module__}.{cls.__qualname__}"


def _name(exc: BaseException) -> str:
    return _class_name(type(exc))


def _facts(exc: BaseException) -> dict[str, Any]:
    read = next((_FACTS[name] for cls in type(exc).__mro__ if (name := _class_name(cls)) in _FACTS), None)
    if read is None and type(exc).__module__.startswith("eclume_server."):
        read = _ours
    if read is None:
        return {}
    try:
        return read(exc)
    except Exception as failure:  # noqa: BLE001 — an attribute a library changed must not cost the line
        return {"undescribed": _name(failure)}


def describe(exc: BaseException) -> str:
    """The class of the exception and what is known to be safe about it, in one line; never its text."""
    facts = " ".join(f"{key}={value}" for key, value in _facts(exc).items() if value is not None)
    return f"{_name(exc)}: {facts}" if facts else _name(exc)


def _traceback(exc: BaseException, seen: set[int]) -> Iterator[str]:
    """As Python prints it, chain and groups included, with `describe` where the text of each exception would be."""
    chain: list[tuple[BaseException, str]] = []
    link, current = "", exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        chain.append((current, link))
        if current.__cause__ is not None:
            link, current = (
                "\nThe above exception was the direct cause of the following exception:\n\n",
                current.__cause__,
            )
        else:
            link = "\nDuring handling of the above exception, another exception occurred:\n\n"
            current = None if current.__suppress_context__ else current.__context__
    for one, after in reversed(chain):
        if one.__traceback__ is not None:
            yield "Traceback (most recent call last):\n"
            yield from traceback.format_tb(one.__traceback__)  # files, lines and code; never the locals
        yield f"{describe(one)}\n"
        if isinstance(one, BaseExceptionGroup):
            for number, member in enumerate(one.exceptions[:_GROUP_LIMIT], 1):
                yield f"--- {number} of {len(one.exceptions)} in the group ---\n"
                yield from _traceback(member, seen)
        yield after


def _argument_of_message(value: Any, *, arq: bool) -> Any:  # noqa: ANN401 — whatever a log call received
    if isinstance(value, BaseException):
        return describe(value)
    if isinstance(value, str):
        return WITHHELD if arq and not _ARQ_TEXT.fullmatch(value) else value
    if isinstance(value, _PLAIN):
        return value
    if isinstance(value, Mapping):
        return {key: _argument_of_message(item, arq=arq) for key, item in value.items()}
    if isinstance(value, list | tuple):
        items = [_argument_of_message(item, arq=arq) for item in value]
        return tuple(items) if isinstance(value, tuple) else items
    return f"<{_class_name(type(value))}>"


def _message(record: logging.LogRecord) -> str:
    library = record.name.partition(".")[0]
    if library not in _TEMPLATES:
        # The text may be inside the message already: the line of code that logged says which message it is.
        frame = traceback.FrameSummary(record.pathname, record.lineno or 0, record.funcName or "")
        return f"{record.pathname}:{record.lineno}: {frame.line}"
    if isinstance(record.msg, BaseException):
        return describe(record.msg)
    template = str(record.msg)
    if library == "uvicorn":
        # Starlette hands it a whole traceback as the message; `create_app` logs that exception as one.
        first, _, rest = template.partition("\n")
        template = f"{first} {WITHHELD}" if rest else first
    if not record.args:
        return template
    try:
        return template % _argument_of_message(record.args, arq=library == "arq")
    except (TypeError, ValueError):
        return template


def _exc_info(record: logging.LogRecord) -> Any:  # noqa: ANN401 — what logging takes as `exc_info`
    """The record's own, or that of an exception uvicorn only names, as when it cannot bind or build the app."""
    if record.exc_info or not record.name.startswith("uvicorn"):
        return record.exc_info
    named = (record.msg, *(record.args if isinstance(record.args, tuple) else ()))
    exc = next((value for value in named if isinstance(value, BaseException)), None)
    return None if exc is None else (type(exc), exc, exc.__traceback__)


class SafeFormatter(JsonFormatter):
    """The shared JSON line, with no text of an exception in it."""

    def format(self, record: logging.LogRecord) -> str:  # noqa: D102 — logging.Formatter contract
        fields = record.__dict__ | {"msg": _message(record), "args": None, "exc_info": _exc_info(record)}
        return super().format(logging.makeLogRecord(fields))

    def formatException(self, ei: Any) -> str:  # noqa: ANN401, D102, N802 — logging.Formatter contract
        return "" if ei[1] is None else "".join(_traceback(ei[1], set())).rstrip()


def _lost(record: logging.LogRecord) -> None:
    """In place of logging's own report of a line it could not write, which prints the raw arguments."""
    failure = _name(sys.exception() or RuntimeError())
    with contextlib.suppress(Exception):  # stderr may be closed too, and a log call never raises
        sys.stderr.write(f"log line lost ({failure}): {record.levelname} {record.pathname}:{record.lineno}\n")


def _uncaught(cls: type[BaseException], exc: BaseException, trace: TracebackType | None) -> None:
    if issubclass(cls, KeyboardInterrupt):
        sys.__excepthook__(cls, exc, trace)
        return
    log.critical("uncaught exception", exc_info=(cls, exc, trace))


def _uncaught_in_thread(args: threading.ExceptHookArgs) -> None:
    if args.exc_value is not None and args.exc_type is not SystemExit:
        log.error("uncaught exception in a thread", exc_info=args.exc_value)


def _unraisable(args: sys.UnraisableHookArgs) -> None:
    log.error("exception ignored by the interpreter", exc_info=args.exc_value)


def configure_logs(stream: TextIO | None = None) -> logging.Handler:
    """The log of a process of the server: `eclume_engines.logs.configure_logs`, safe and for every logger.

    The root logger gets the handler too, at its own level (WARNING): what a library logs goes out by the same
    rule, and a library that would install a handler of its own there, as the MCP one, finds it taken.
    """
    handler = configure_shared_logs(stream=stream)
    handler.setFormatter(SafeFormatter())
    handler.handleError = _lost
    root = logging.getLogger()
    for old in [h for h in root.handlers if isinstance(h.formatter, SafeFormatter)]:
        root.removeHandler(old)
    root.addHandler(handler)
    # A hook someone else installed (the test runner) stays.
    if sys.excepthook is sys.__excepthook__:
        sys.excepthook = _uncaught
    if threading.excepthook is threading.__excepthook__:
        threading.excepthook = _uncaught_in_thread
    if sys.unraisablehook is sys.__unraisablehook__:
        sys.unraisablehook = _unraisable
    return handler


__all__ = ["SafeFormatter", "configure_logs", "describe"]
