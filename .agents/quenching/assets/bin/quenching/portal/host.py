"""The door of a host: a program of the project that mounts the portal with panels of its own.

The host puts `.agents/quenching/assets/bin` of its own repository on `sys.path` and imports from here; nothing else of
the pillar is part of the contract (`docs/standards/architecture/specs-portal.md` §The extension contract).

* `serve` is the portal of `cq portal serve`, on loopback with its token, plus the extensions.
* `embed` is for a host that serves other people, each request answered for the `Caller` its function names. The host
  owns the socket and calls `Portal.handle` on a worker thread. It proves who is calling and checks the Origin of a
  request that changes something, because the loopback gates are off.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from importlib.util import find_spec

from quenching.common.config import find_repo_root
from quenching.common.git import unattended
from quenching.common.lent import borrow, lend
from quenching.portal.extension import CONTRACT, Extension, HostRefused, Section
from quenching.portal.panel import (Action, Caller, Card, CardRow, Event, InboxItem, Link, Metric, NotSetUp, Panel,
                                    PortalContext, Refused, Request, Search, SearchItem, Summary)
from quenching.portal.server import STORE, Portal, make_server, respond, url_of
from quenching.portal.words import Words

_LENDER = "quenching.specs.store_loan"      # what `cq` lends at dispatch; a host has no dispatch


def _open(root: str):
    """`(root, store, lender)` of the repository at `root`, as `cq portal serve` opens it."""
    if borrow(STORE) is None and find_spec("quenching.specs") is not None:
        lend(STORE, _LENDER)
    lender = borrow(STORE)
    if lender is None:
        raise HostRefused("portal-no-store", "the portal reads the specs store, and the quenching-specs module is not "
                                             "installed here", "`cq deploy --target . --modules quenching-specs --write`")
    root = find_repo_root(root)
    with unattended():
        store, refusal = lender.open_store(root)
    if refusal:
        raise HostRefused(refusal.get("code", "portal-no-store"), refusal.get("message", "the store did not open"),
                          refusal.get("remedy", ""))
    return root, store, lender


def _start(root: str, store, lender) -> None:
    lender.serve_in_background(root, store)
    lender.warm(root, store)


def embed(root: str, caller: Callable[[Request], Caller | None], *, extensions: Iterable[Extension] = (),
          core: Iterable[str] | None = None, read_only: bool = False, language: str | None = None) -> Portal:
    """The portal of the project at `root` for a host that answers for the person of each request.

    `caller` is asked on every request, assets included, and answers None for one that may not enter; it may also raise
    `Refused`. `core` names the core panels to keep (every one but Configuração and Deploy when omitted). The work
    screens only read; `read_only` stops the extensions' own writes too. `language` (`pt-BR` or `en`) wins over the
    `shared.portal.language` of the project."""
    root, store, lender = _open(root)
    portal = Portal(root, caller=caller, extensions=extensions, core=core, read_only=read_only, store=store,
                    lender=lender, language=language)
    _start(root, store, lender)
    return portal


def serve(root: str, *, host: str = "127.0.0.1", port: int = 0, extensions: Iterable[Extension] = (),
          core: Iterable[str] | None = None, read_only: bool = False, language: str | None = None):
    """A bound loopback server over the project at `root`, for the person at this machine: call `serve_forever()` on it
    and open `url_of(server.portal)`, whose link works once. `language` is `embed`'s."""
    root, store, lender = _open(root)
    server = make_server(root, host, port, read_only, store=store, lender=lender, extensions=extensions, core=core,
                         language=language)
    _start(root, store, lender)
    return server


__all__ = ["CONTRACT", "Action", "Caller", "Card", "CardRow", "Event", "Extension", "HostRefused", "InboxItem", "Link",
           "Metric", "NotSetUp", "Panel", "Portal", "PortalContext", "Refused", "Request", "Search", "SearchItem",
           "Section", "Summary", "Words", "embed", "respond", "serve", "url_of"]
