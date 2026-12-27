"""What a project adds to the portal: an `Extension` of panels, sections and files, under a versioned contract.

Only a host passes one (`host.py`); `cq portal serve` passes none and imports no code of the project. The core reads a
declaration once, when it is mounted, and never trusts it to be right: a panel that does not load, breaks the contract or
takes an id already used becomes a placeholder that says why, and whatever a mounted panel answers is checked before it
joins the shell's page. The one thing that refuses the whole extension is a declaration the core cannot place: another
contract, a section or a file it cannot serve.
"""
from __future__ import annotations

import json
import re
import sys
import threading
import traceback
from asyncio import CancelledError
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path
from typing import Any, Callable, Mapping

from quenching.portal.panel import (ACTIONS, SECTIONS, Action, Card, CardRow, Event, InboxItem, Link, Metric,
                                    NotSetUp, Panel, PortalContext, Search, SearchItem, Summary)
from quenching.portal.words import tr

#: The version of the panel and kit contract, apart from quenching's: the first number moves when an extension would
#: break, the second when something is added. `js/kit.js` repeats it.
CONTRACT = "1.2"
#: The first contract under which a panel is asked for a `search` and a `card`: before it, those names were its own.
_ASKS = (1, 2)
_NAME = re.compile(r"[a-z0-9-]+")
_FILE = re.compile(r"[A-Za-z0-9_-]+(?:[./][A-Za-z0-9_-]+)*\.(?:js|css)")
#: What ends the event loop or the task of a host when the code of a project raises it: a failure like any other here.
ENDS = (SystemExit, CancelledError)
#: What the code of a project may raise without taking the portal down. A `KeyboardInterrupt` is the person at the
#: terminal, and goes on.
FAILURES = (Exception, *ENDS)
#: How many items of one list of a panel are read: one that never ends would grow until the process does.
MAX_ITEMS = 200
#: How many rows one card of a panel holds.
MAX_ROWS = 8
_VERSION = re.compile(r"([0-9]{1,4})\.([0-9]{1,4})")


class HostRefused(ValueError):
    """The portal does not start for this host: a stable `code`, the reason and the way out."""

    def __init__(self, code: str, message: str, remedy: str = "") -> None:
        super().__init__(f"{message}: {remedy}" if remedy else message)
        self.code, self.message, self.remedy = code, message, remedy


class _Breach(Exception):
    """The rule of the contract a panel breaks, in fixed words: every caller reads them, so they never quote what the
    panel declared, a path or the message of an error."""


@dataclass(frozen=True)
class Section:
    """A group of the navigation, between the core's Specs and Suporte; `order` places it among the extensions' own."""

    id: str
    title: str
    order: int = 100


@dataclass(frozen=True)
class Extension:
    """What a project adds. `contract` is the version it was written against.

    An entry of `panels` is a `Panel`, or a function with no argument that returns one, so an import that fails takes
    down that panel alone. `files` are the modules and stylesheets its screens share, by the name they are served under
    (`/extensions/<name>/<file>`)."""

    name: str
    contract: str
    panels: tuple[Panel | Callable[[], Panel], ...] = ()
    sections: tuple[Section, ...] = ()
    files: Mapping[str, Path] = field(default_factory=dict)


def _agree(extension: Extension) -> tuple[int, int]:
    """The version the extension was written for; refuse one this core does not offer."""
    offered = tuple(map(int, CONTRACT.split(".")))
    match = _VERSION.fullmatch(extension.contract) if isinstance(extension.contract, str) else None
    if match is None:
        raise HostRefused("sp-portal-contract", f"extension {extension.name} names no contract version",
                          f'declare `contract="{CONTRACT}"`')
    asked = int(match[1]), int(match[2])
    if asked[0] == offered[0] and asked[1] <= offered[1]:
        return asked
    remedy = ("update quenching in this project (`cq deploy --target . --write`)" if asked > offered
              else f"update the extension to contract {CONTRACT}, or keep the quenching it was written for")
    raise HostRefused("sp-portal-contract", f"extension {extension.name} needs portal contract {extension.contract} "
                                            f"and this quenching offers {CONTRACT}", remedy)


def _servable(path: object, suffix: str) -> str:
    """Why `path` cannot be served as `suffix`, or ""."""
    if not isinstance(path, Path) or not path.is_absolute():
        return "must be an absolute path"
    if path.suffix != suffix:
        return f"must be a {suffix} file"
    try:        # a link is served by what it leads to
        led = path.resolve()
    except (OSError, RuntimeError):
        return "leads nowhere"
    return "" if led.suffix == suffix else f"leads to a file that is not {suffix}"


def plain(value: Any) -> Any:
    """`value` as the page will read it. Raises on what is not JSON, so it is one panel's failure, not the page's."""
    return json.loads(json.dumps(value, allow_nan=False))


def _texts(item: object, *names: str) -> None:
    for name in names:
        if not isinstance(getattr(item, name), str):
            raise TypeError(f"{type(item).__name__}.{name} must be text")


def _log(line: str) -> None:
    """One line on the host's stderr, which may be closed, broken or missing: a log that fails fails no answer."""
    try:
        if sys.stderr is not None:
            print(f"quenching portal: {line}", file=sys.stderr)
    except Exception:  # noqa: BLE001 — there is nowhere left to say it
        pass


def _named(exc: BaseException) -> str:
    """The type of a failure and the line that raised it, never its message: it may quote a credential or an address."""
    last = traceback.extract_tb(exc.__traceback__)[-1:]
    return type(exc).__name__ + (f" at {last[0].filename}:{last[0].lineno}" if last else "")


def tell(what: str, exc: BaseException) -> None:
    """Say on the host's stderr what failed while answering a person, and where."""
    _log(f"{what} failed: {_named(exc)}")


class Guest(Panel):
    """A panel of an extension as the server mounts it: its declaration read once, its answers checked every time.

    With no `panel` it is the placeholder of one that could not be mounted, always `unknown`; `rule` says why. It is kept
    as it is and put in a sentence at each answer: the mount runs before any request says its language."""

    def __init__(self, extension: str, panel_id: str, panel: Panel | None = None, *, title: str = "",
                 section: str = "settings", rule: str = "", sections: tuple[str, ...] = SECTIONS,
                 contract: tuple[int, int] = (0, 0)) -> None:
        self.extension, self.panel, self.rule, self.contract = extension, panel, rule, contract
        self.id, self.title, self.section, self.order = panel_id, title or panel_id, section, 1000
        #: One write of this panel at a time; the portal's own lock is never held for an extension.
        self.writing = threading.RLock()
        self.files: dict[str, Path] = {}
        self._reads, self._writes = {}, {}
        self._declared = super().describe()
        if panel is not None:
            self._take(panel, sections)
        self._declared["extension"] = extension

    def _take(self, panel: Panel, sections: tuple[str, ...]) -> None:
        """Read the declaration; raise `_Breach` with the rule it breaks."""
        links = tuple(panel.links)
        if not all(isinstance(link, Link) for link in links):
            raise _Breach("an entry of `links` is not a Link")
        for item, names in ((panel, ("title", "source", "cli", "icon")), *((ln, ("view", "title", "icon")) for ln in links)):
            for name in names:
                if not isinstance(getattr(item, name), str):
                    raise _Breach(f"`{name}` must be text")
        if not panel.title:
            raise _Breach("it has no title")
        if panel.section not in sections:
            raise _Breach("its section is not one of the portal or of an extension")
        if not isinstance(panel.order, int):
            raise _Breach("the order must be a whole number")
        self._reads, self._writes = dict(panel.reads()), dict(panel.writes())
        for name in (*self._reads, *self._writes):
            if not isinstance(name, str) or not _NAME.fullmatch(name):
                raise _Breach("a read or write name must be lower-case letters, digits and dashes")
        for write in self._writes.values():
            if not isinstance(write, Action):
                raise _Breach("a write is not an Action")
            for action in (write.action, *write.also):
                if action and action not in ACTIONS and not action.startswith(f"{self.extension}:"):
                    raise _Breach("a write names an action of another extension")
        self.title, self.section, self.order = panel.title, panel.section, panel.order
        self.source, self.cli, self.icon, self.links = panel.source, panel.cli, panel.icon, links
        self._declared = plain(super().describe())
        for kind, path in (("js", panel.screen), ("css", panel.style)):
            if not path and kind == "js" or path is None:
                continue
            why = _servable(path, f".{kind}") or ("" if path.is_file() else "does not exist")
            if why:
                raise _Breach(f"the {'screen' if kind == 'js' else 'stylesheet'} {why}")
            route = f"/screens/{self.id}.{kind}"
            self.files[route] = path
            self._declared["screen" if kind == "js" else "style"] = route

    def describe(self) -> dict[str, Any]:
        return dict(self._declared)

    def reads(self) -> Mapping[str, Any]:
        return self._reads

    def writes(self) -> Mapping[str, Action]:
        return self._writes

    def renew(self, ctx: PortalContext) -> None:
        if self.panel is None:
            return
        try:
            self.panel.renew(ctx)
        except FAILURES as exc:  # noqa: BLE001 — it keeps what it had, and the others are asked
            tell(f"panel {self.id}: renew", exc)

    def unknown(self, reason: str = "", **more: Any) -> dict[str, Any]:
        return Summary("unknown", source=self.source, reason=reason, **more).payload()

    def offers(self, name: str) -> bool:
        """Whether the panel declares its own `name` (`search`, `card`) under a contract that has it: one that does not
        is never asked."""
        if self.panel is None or self.contract < _ASKS:
            return False
        return name in getattr(self.panel, "__dict__", ()) or getattr(type(self.panel), name) is not getattr(Panel, name)

    def lost(self, question: str, reason: str = "", text: str = "", partial: bool = False) -> Any:
        """What `question` answers when the panel gave nothing: it failed, is late or holds too many threads."""
        if question == "found":
            return [], [{"panel": self.id, "what": self.title, "why": reason or text}]
        if question == "carded":
            return {"panel": self.id, "title": self.title, "rows": [], "unread": reason or text, "note": ""}
        return self.unknown(reason, text=text, partial=partial), [], []

    def _summary(self, ctx: PortalContext) -> dict[str, Any]:
        if self.panel is None:
            return self.unknown(tr("não foi montado: {rule}", rule=self.rule))
        try:
            if why := self.panel.available(ctx):
                return self.unknown(str(why), unset=isinstance(why, NotSetUp))
            found = self.panel.summary(ctx)
            if not isinstance(found, Summary):
                raise TypeError("not a Summary")
            _texts(found, "text", "source", "reason")
            for metric in found.metrics:
                if not isinstance(metric, Metric):
                    raise TypeError("not a Metric")
                _texts(metric, "label", "value", "unit", "text", "source", "href")
                for state, count in metric.bar:
                    if not isinstance(state, str) or not isinstance(count, int):
                        raise TypeError("Metric.bar must be (state, count) pairs")
            if not isinstance(found.waiting, int) or not isinstance(found.overlap, int):
                raise TypeError("the counts must be whole numbers")
            return plain(found.payload())
        except FAILURES as exc:  # noqa: BLE001 — one panel's failure is its own state
            tell(f"panel {self.id}: summary", exc)
            return self.unknown(tr("o resumo falhou: {kind}", kind=type(exc).__name__))

    def found(self, ctx: PortalContext) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        """`(items, unread)` of the panel for the search, as plain JSON. What it did not give is named in `unread`."""
        try:
            if why := self.panel.available(ctx):
                return ([], []) if isinstance(why, NotSetUp) else self.lost("found", str(why))
            said = self.panel.search(ctx)
            if not isinstance(said, Search) or isinstance(said.unread, str):
                raise TypeError("not a Search")
            items, cut = self._items(said.items, SearchItem, "id", "title", "href", "text", "kind")
            kinds = list(islice(said.unread, MAX_ITEMS))
            if not all(isinstance(kind, str) for kind in kinds):
                raise TypeError("Search.unread must be text")
            unread = [{"panel": self.id, "what": kind, "why": ""} for kind in kinds]
            if cut:
                unread += self.lost("found", tr("uma lista foi cortada em {n} itens", n=MAX_ITEMS))[1]
            return items, plain(unread)
        except FAILURES as exc:  # noqa: BLE001 — one panel's failure costs its own items
            tell(f"panel {self.id}: search", exc)
            return self.lost("found", tr("a busca falhou: {kind}", kind=type(exc).__name__))

    def carded(self, ctx: PortalContext) -> dict[str, Any] | None:
        """The panel's card as plain JSON, or None for none; one it did not give says why in `unread`."""
        try:
            if why := self.panel.available(ctx):
                return None if isinstance(why, NotSetUp) else self.lost("carded", str(why))
            card = self.panel.card(ctx)
            if card is None:
                return None
            if not isinstance(card, Card):
                raise TypeError("not a Card")
            _texts(card, "title", "unread")
            rows, cut = self._items(card.rows, CardRow, "text", "state", "href", "detail", most=MAX_ROWS)
            note = tr("o cartão foi cortado em {n} linhas", n=MAX_ROWS) if cut else ""
            return {"panel": self.id, "title": card.title or self.title, "rows": rows, "unread": card.unread,
                    "note": note}
        except FAILURES as exc:  # noqa: BLE001 — one panel's failure costs its own card
            tell(f"panel {self.id}: card", exc)
            return self.lost("carded", tr("o cartão falhou: {kind}", kind=type(exc).__name__))

    def _items(self, found: Any, kind: type, *texts: str,
               most: int = MAX_ITEMS) -> tuple[list[dict[str, Any]], bool]:
        """The first `most` of `found`, and whether it held more."""
        items, found, end = [], iter(found), object()
        for item in islice(found, most):
            if not isinstance(item, kind) or getattr(item, "panel", self.id) != self.id:
                raise TypeError(f"not {kind.__name__}s of this panel")
            _texts(item, *texts)
            if kind is InboxItem and not isinstance(item.unread, bool):
                raise TypeError("InboxItem.unread must be true or false")
            items.append(plain(item.payload()))
        return items, len(items) == most and next(found, end) is not end

    def answers(self, ctx: PortalContext) -> tuple[dict[str, Any], list[dict], list[dict]]:
        """`(summary, inbox, today)` for the shell, as plain JSON. A list that fails leaves the summary `partial`:
        what waits there is not known, and none shown is not "none waits". One that was cut says so in the reason."""
        summary = self._summary(ctx)
        if self.panel is None or summary["state"] == "unknown" and summary["reason"]:
            return summary, [], []
        inbox, today, cut = [], [], False
        try:
            inbox, cut = self._items(self.panel.inbox(ctx), InboxItem, "id", "title", "state", "href", "since", "kind", "text")
        except FAILURES as exc:  # noqa: BLE001 — said by `partial`
            tell(f"panel {self.id}: inbox", exc)
            summary["partial"] = True
        summary["partial"] = summary["partial"] or cut or any(item["unread"] for item in inbox)
        try:
            today, more = self._items(self.panel.today(ctx), Event, "at", "title", "text", "href", "state")
            cut = cut or more
        except FAILURES as exc:  # noqa: BLE001 — the events of the day are lost, nothing waits on them
            tell(f"panel {self.id}: today", exc)
        if cut and not summary["reason"]:
            summary["reason"] = tr("uma lista foi cortada em {n} itens", n=MAX_ITEMS)
        return summary, inbox, today


@dataclass(frozen=True)
class Mounted:
    """What the server serves of the extensions: every section in order (the core's among them), the titles of the
    ones they add, the panels and the one table of files, by the exact path of the request."""

    sections: tuple[str, ...] = SECTIONS
    titles: Mapping[str, str] = field(default_factory=dict)
    panels: tuple[Guest, ...] = ()
    files: Mapping[str, Path] = field(default_factory=dict)


def _peek(item: Any, name: str) -> str:
    """The text `item` declares as `name`, or "": read again for a placeholder, when it may be what failed."""
    try:
        found = getattr(item, name, "")
        return found if isinstance(found, str) else ""
    except FAILURES:
        return ""


def _guest(extension: Extension, number: int, entry: Any, sections: tuple[str, ...], taken: set[str],
           contract: tuple[int, int]) -> Guest:
    """One entry of `panels` mounted, or its placeholder."""
    panel, why = None, ""
    try:
        panel = entry if isinstance(entry, Panel) else entry()
        if not isinstance(panel, Panel):
            raise _Breach("it is not a Panel of quenching.portal.host")
        if not isinstance(panel.id, str) or not _NAME.fullmatch(panel.id):
            raise _Breach("its id must be lower-case letters, digits and dashes")
        if panel.id in taken:
            raise _Breach("its id is already used, by the core or by another panel")
        return Guest(extension.name, panel.id, panel, sections=sections, contract=contract)
    except FAILURES as exc:  # noqa: BLE001 — a panel that does not mount is shown with its reason
        rule = str(exc) if isinstance(exc, _Breach) else ""
        _log(f"extension {extension.name}: panel {number} was not mounted: {rule or _named(exc)}")
        why = rule or type(exc).__name__
    named = panel if panel is not None else entry
    own, title, section = (_peek(named, name) for name in ("id", "title", "section"))
    if not _NAME.fullmatch(own) or own in taken:
        own = f"{extension.name}-panel-{number}"
        while own in taken:
            own += "-x"
    title = title or _peek(entry, "__name__")
    return Guest(extension.name, own, rule=why, title=title,
                 section=section if section in sections else "settings")


def mount(extensions: tuple[Extension, ...], reserved: set[str]) -> Mounted:
    """Mount `extensions` beside the core, whose panel ids are `reserved`, those the host left out included."""
    names: set[str] = set()
    added: list[Section] = []
    files: dict[str, Path] = {}
    asked: dict[str, tuple[int, int]] = {}
    for extension in extensions:
        if not isinstance(extension, Extension) or not isinstance(extension.name, str) \
                or not _NAME.fullmatch(extension.name) or extension.name in names:
            raise HostRefused("sp-portal-extension", "an extension needs a name of its own, in lower-case letters, "
                                                     "digits and dashes")
        names.add(extension.name)
        asked[extension.name] = _agree(extension)
        for section in extension.sections:
            if not isinstance(section, Section) or not isinstance(section.id, str) or not _NAME.fullmatch(section.id) \
                    or section.id in (*SECTIONS, *(s.id for s in added)) or not isinstance(section.title, str) \
                    or not section.title or not isinstance(section.order, int):
                raise HostRefused("sp-portal-extension", f"extension {extension.name}: a section needs an id of its "
                                                         f"own, a title and a whole-number order, not {section!r}")
            added.append(section)
        for name, path in extension.files.items():
            why = "" if isinstance(name, str) and _FILE.fullmatch(name) else "is served under a name like `common.js`"
            why = why or _servable(path, "." + name.rsplit(".", 1)[-1])
            if why:
                raise HostRefused("sp-portal-extension", f"extension {extension.name}: the file {name!r} {why}")
            files[f"/extensions/{extension.name}/{name}"] = path
    added.sort(key=lambda s: (s.order, s.id))
    sections = (*SECTIONS[:-1], *(s.id for s in added), SECTIONS[-1])
    taken, panels = set(reserved), []
    for extension in extensions:
        for number, entry in enumerate(extension.panels, 1):
            guest = _guest(extension, number, entry, sections, taken, asked[extension.name])
            taken.add(guest.id)
            files.update(guest.files)
            panels.append(guest)
    return Mounted(sections, {s.id: s.title for s in added}, tuple(panels), files)


__all__ = ["CONTRACT", "FAILURES", "Extension", "Guest", "HostRefused", "Mounted", "Section", "mount", "plain", "tell"]
