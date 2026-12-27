"""What a provider's failure says when the text at hand is of a library: a sentence of ours, chosen by class.

The text of an exception is never read: it is not written for who will see the failure. What the provider itself
answers is another matter and is not told here.
"""

from __future__ import annotations

import errno
import socket
import ssl
from typing import TYPE_CHECKING

from eclume_server.agents.base import PROVIDER_NOT_CONFIGURED, PROVIDER_UNAVAILABLE, ProviderError

if TYPE_CHECKING:
    from collections.abc import Iterator

# In order: of a server with two addresses, or of a chain, the first line that fits is the one to act on.
_BY_CLASS: tuple[tuple[type[BaseException], str], ...] = (
    (ssl.SSLCertVerificationError, "its certificate was not accepted"),
    (ssl.SSLError, "the TLS handshake failed"),
    (socket.gaierror, "the name in its address was not found"),
    (ConnectionRefusedError, "it refused the connection"),
    (ConnectionError, "the connection was closed halfway"),
    (TimeoutError, "it took too long to answer"),
)
_UNREACHABLE = {errno.ENETUNREACH, errno.EHOSTUNREACH}
# httpx, the httpx2 of the Anthropic SDK and what is under each have classes of their own with the same names.
_BY_NAME = {
    "RemoteProtocolError": "it did not answer in HTTP, or closed the connection before answering",
    "LocalProtocolError": "the request could not be written in HTTP",
    "ReadError": "the connection was closed halfway",
    "WriteError": "the connection was closed halfway",
}


def _links(exc: BaseException | None) -> Iterator[BaseException]:
    """The exception, the ones behind it and the members of each group."""
    seen: set[int] = set()
    waiting = [exc]
    while waiting:
        one = waiting.pop(0)
        if one is None or id(one) in seen:
            continue
        seen.add(id(one))
        yield one
        if isinstance(one, BaseExceptionGroup):
            waiting += one.exceptions
        waiting.append(one.__cause__ or one.__context__)


def _what(exc: BaseException) -> str:
    links = list(_links(exc))
    for kind, words in _BY_CLASS:
        if any(isinstance(link, kind) for link in links):
            return words
    if any(isinstance(link, OSError) and link.errno in _UNREACHABLE for link in links):
        return "the network does not reach it"
    return next((_BY_NAME[name] for link in links if (name := type(link).__name__) in _BY_NAME), "the network failed")


def no_connection(who: str, exc: BaseException) -> ProviderError:
    """The failure of a request that got no answer from `who`."""
    return ProviderError(PROVIDER_UNAVAILABLE, f"No connection to {who}: {_what(exc)}.")


def not_started(command: str, exc: OSError) -> ProviderError:
    """The failure of a command of the server that did not start."""
    why = {
        errno.ENOENT: "it is not installed in the worker",
        errno.EACCES: "the worker has no permission to run it",
        errno.E2BIG: "the instructions are too long for a command line",
    }.get(exc.errno or 0, "the system refused to start it")
    return ProviderError(PROVIDER_NOT_CONFIGURED, f"The command {command} did not run: {why}.")
