"""Size ceilings for write bodies that were bounded only by the request body limit.

Each ceiling is a deliberate exception to the contract's "do not tighten input validation"
rule (docs/standards/api/contrato-v1.md, 2.28.0). Values already stored above a ceiling stay
readable; only new writes are limited.
"""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from pydantic import AfterValidator, Field

MAX_SEGMENT_TEXT = 20000
MAX_PERSON_NOTES = 4000
MAX_EMAIL = 254
MAX_CONTENT_TYPE = 1024
MAX_COLLECTION_NAME = 200
MAX_COLLECTION_DESCRIPTION = 2000
MAX_RECORDING_TAGS = 50
MAX_RECORDING_TAG_LENGTH = 64
MAX_RECORDING_COLLECTIONS = 100
MAX_METADATA_ENTRIES = 50
MAX_METADATA_KEY_LENGTH = 64
MAX_METADATA_VALUE_LENGTH = 1000
MAX_ALLOWED_TOOLS = 100
MAX_TOOL_NAME_LENGTH = 64

# The largest number an `integer` and a `bigint` column hold.
MAX_INTEGER = 2**31 - 1
MAX_BIGINT = 2**63 - 1
# The numbers of a body, a query or a path that go to such a column; the lowest one is the field's own.
StoredInteger = Annotated[int, Field(le=MAX_INTEGER)]
StoredBigInt = Annotated[int, Field(le=MAX_BIGINT)]

# U+0000 and lone surrogates: a JSON escape writes them, no Postgres text holds them.
NOT_IN_POSTGRES = re.compile("[\x00\ud800-\udfff]")
# What XML 1.0 refuses, the complement of its `Char`: the control characters but tab, line feed and carriage return, the
# surrogates, U+FFFE and U+FFFF. Postgres holds most of them, so a text loses them on its way to a file, not when stored.
NOT_IN_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
NOT_STORABLE = "has a character the database cannot store"
# The text of a body, a query or a path that goes to the database. A pattern stacks with the field's own limits and
# keeps their messages; pydantic refuses by itself a lone surrogate in a text that has one.
StoredText = Annotated[str, Field(pattern=r"^[^\x00]*$")]
# A tag of a recording, at the upload and at an edit: the registry (`tags`) takes no longer one.
RecordingTag = Annotated[StoredText, Field(min_length=1, max_length=MAX_RECORDING_TAG_LENGTH)]


def _storable(value: Any) -> Any:  # noqa: ANN401 — a text, or any value of a JSON column
    if isinstance(value, str) and NOT_IN_POSTGRES.search(value):
        raise ValueError(NOT_STORABLE)
    if isinstance(value, float) and not math.isfinite(value):
        msg = "must be a finite number"
        raise ValueError(msg)
    return value


# The same rule where the type is not a plain text, or its published schema stays as it is (the MCP tools).
STORABLE = AfterValidator(_storable)

# What an HTTP header and an environment variable both take: printable ASCII, with no space at either end.
_KEY = re.compile(r"[!-~](?:[ -~]*[!-~])?")


def is_key(value: str) -> bool:
    """Whether `value` can be an API key or a token: something a request can carry as it is."""
    return _KEY.fullmatch(value) is not None


def _key(value: str) -> str:
    if not is_key(value):
        msg = "must have only printable ASCII characters, with no space or line break at either end"
        raise ValueError(msg)
    return value


# A key or a token an admin saves. Refused, never trimmed: what is stored is what was sent. The message never quotes
# it. The limit also refuses a lone surrogate, which could not be encrypted.
SecretText = Annotated[str, Field(min_length=1), AfterValidator(_key)]


def drop_unstorable[T](value: T) -> T:
    """`value`, a text or any JSON value, without the characters of `NOT_IN_POSTGRES`; the rest stays as it came.

    For a text a machine wrote, which nobody can correct; what a person sends is refused instead (`StoredText`).
    """
    if isinstance(value, str):
        return NOT_IN_POSTGRES.sub("", value)
    if isinstance(value, list):
        return [drop_unstorable(item) for item in value]
    if isinstance(value, dict):
        return {drop_unstorable(key): drop_unstorable(item) for key, item in value.items()}
    return value


def drop_not_in_xml(text: str) -> str:
    """`text` without the characters of `NOT_IN_XML`: whatever writes XML (a .docx, for one) passes its text here."""
    return NOT_IN_XML.sub("", text)


def _in_range(value: datetime) -> datetime:
    day = timedelta(days=1)
    try:
        # A date with no offset is read in the process's time zone, as the database driver does.
        instant = value.astimezone(UTC)
        instant - day, instant + day
    except (OverflowError, ValueError):
        msg = "is too close to the first or the last date there is"
        raise ValueError(msg) from None
    return value


# A date whose instant, in UTC, is a day away from the first and the last one: Postgres and Python can hold it.
IN_RANGE = AfterValidator(_in_range)
# The last date `IN_RANGE` accepts, for a date the server works out from one it took.
LATEST = datetime.max.replace(tzinfo=UTC) - timedelta(days=1)
