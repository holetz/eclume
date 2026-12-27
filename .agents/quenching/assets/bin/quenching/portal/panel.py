"""The panel contract of the portal: what a screen declares, how it summarizes its front and what waits for a person.

Ported from bricksmith (`src/bricksmith/portal/panel.py`). A panel is a plain Python object, testable without a
server. It declares its identity (`id`, `title`, `section`, `order`), its screen module, its data source and the CLI
command equivalent to its screen; it answers `Panel.summary` (one `Summary`), `Panel.inbox` (the `InboxItem` waiting
for someone) and the named reads of `Panel.reads`, which the server mounts under `GET /api/panels/<id>/<read>`, and
the named `Action` of `Panel.writes`, mounted under `POST /api/panels/<id>/<write>`. An action names the role-policy
action it is (`specs/roles.py`), which the server checks before running it. A write or a read refuses by raising
`Refused` with its status and code. A panel that cannot work in this project says why through `Panel.available`; the
shell then shows it `unknown` with that reason instead of calling it.

A project extends the portal with panels of its own (`extension.py`), under the contract version declared there. What
an extension may rest on is written in `docs/standards/architecture/specs-portal.md` §The extension contract.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from quenching.common.language import DEFAULT

#: The states of a summary, lightest first: the aggregate of many panels is the heaviest of them.
STATES = ("ok", "unknown", "running", "attention", "critical")
#: The sections of the navigation, in the order the shell shows them (Início, Trabalho, Configuração).
SECTIONS = ("overview", "work", "settings")
#: The role-policy actions a write may name (`quenching.specs.roles.ACTIONS`, repeated: this pillar
#: never imports `specs`).
ACTIONS = ("capture", "prioritize", "approve", "plan", "scope", "assign")
#: An extension's own action, `<extension>:<name>`: outside the role policy, granted by the host (`Caller.actions`).
_OWN_ACTION = re.compile(r"[a-z0-9-]+:[a-z0-9-]+")
_WEIGHT = {state: weight for weight, state in enumerate(STATES)}

Read = Callable[["PortalContext", Mapping[str, str]], Any]
Run = Callable[["PortalContext", Mapping[str, Any]], Any]


class Refused(Exception):
    """A read or write that refuses: the HTTP status, the refusal code and the message the page shows.

    `extra` is merged into the error body (a `remedy`, the `plan` that replaces a stale one)."""

    def __init__(self, status: int, code: str, message: str, extra: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message
        self.extra = dict(extra or {})


class NotSetUp(str):
    """The reason `Panel.available` gives when nobody set the panel up here: no fault, so the menu marks none."""

    __slots__ = ()


@dataclass(frozen=True)
class Request:
    """What an embedding host is asked about: the method, the target and the headers, their names in lower case."""

    method: str
    target: str
    headers: Mapping[str, str] = field(repr=False)


@dataclass(frozen=True)
class Caller:
    """The person of one request, as the host that embeds the portal vouches for them.

    `id` is what keeps one person's state apart from another's. `actions` is what they may do of the extensions' own
    (`<extension>:<name>`), nothing by default. An action of the core is refused here rather than ignored: a host that
    already sent one would gain writes on the day the core takes them.
    `person` is their id in `specs.people`, given only when the host knows it: a login that happens to equal somebody's
    handle is never taken for them. `credential` is for the host's own panels; the core neither reads nor shows it."""

    id: str
    actions: frozenset[str] = frozenset()
    person: str = ""
    credential: Any = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("a caller needs an id")
        if not isinstance(self.person, str):
            raise ValueError("a caller's person must be text")
        if isinstance(self.actions, (str, bytes, Mapping)):
            raise ValueError("a caller's actions must be a set of names")
        actions = tuple(self.actions)       # read once: checking an iterator would use it up
        if not all(isinstance(a, str) for a in actions):
            raise ValueError("a caller's actions must be a set of names")
        if core := sorted(set(actions).intersection(ACTIONS)):
            raise Refused(500, "sp-portal-core-action", f"the host names {', '.join(core)} in `Caller.actions`, and no "
                                                        "action of the core is granted there")
        object.__setattr__(self, "actions", frozenset(actions))


def heaviest(states: list[str]) -> str:
    """The heaviest of `states` (`ok` when there is none)."""
    return max(states, key=weight, default="ok")


def weight(state: str) -> int:
    """The weight of `state` in `STATES` (an unknown word weighs as `unknown`)."""
    return _WEIGHT.get(state, _WEIGHT["unknown"])


@dataclass(frozen=True)
class Metric:
    """One number of the home screen: its label, the number as the panel read it, the words beside and under it, and
    where it came from. `bar` is `(state, count)` pairs drawn as one segmented bar; `waits` says a person is awaited."""

    label: str
    value: str
    unit: str = ""
    text: str = ""
    source: str = ""
    href: str = ""
    bar: tuple[tuple[str, int], ...] = ()
    waits: bool = False


@dataclass(frozen=True)
class Event:
    """One thing that happened in the store: when (ISO, UTC), what, on which item and the state it left."""

    at: str
    title: str
    text: str = ""
    href: str = ""
    state: str = "unknown"

    def payload(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Link:
    """One entry of the side navigation: the panel's view it opens ("" is the first), its title and its icon."""

    view: str
    title: str
    icon: str


@dataclass(frozen=True)
class Summary:
    """One panel's state: the word, how many items wait for a person, one line of text, where it came from and the
    numbers the home screen shows for it. `overlap` is how many of `waiting` another panel already counts: a sum
    over panels takes it off, the panel's own screen keeps them. `partial` says something was not read, so `waiting` is
    a floor and zero is not "none"; `unset` says the panel is not set up in this project."""

    state: str
    waiting: int = 0
    text: str = ""
    source: str = ""
    reason: str = ""
    metrics: tuple[Metric, ...] = ()
    overlap: int = 0
    partial: bool = False
    unset: bool = False

    def __post_init__(self) -> None:
        if self.state not in STATES:
            raise ValueError(f"summary state must be one of {', '.join(STATES)}, not {self.state!r}")
        if self.waiting < 0:
            raise ValueError("summary waiting must be zero or more")

    def payload(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class InboxItem:
    """One thing waiting for a person: its panel, a stable id, a title, a line of `text`, the state and where the
    shell opens it.

    `action` is the primary action the home screen offers, `{"label", "write", "body"}` naming one of the
    panel's writes; the write itself still passes the role policy. `unread` says the item is something that was not
    read, not something that waits: it is listed, counted nowhere, carries no action and leaves its panel's summary
    `partial`; the panel leaves it out of `Summary.waiting`.
    """

    panel: str
    id: str
    title: str
    state: str = "attention"
    href: str = ""
    since: str = ""
    kind: str = ""
    text: str = ""
    action: Mapping[str, Any] = field(default_factory=dict)
    unread: bool = False

    def payload(self) -> dict[str, Any]:
        return {**asdict(self), "action": {} if self.unread else dict(self.action)}


@dataclass(frozen=True)
class SearchItem:
    """One item a panel offers to the search: its panel, a stable id, the title, where the shell opens it, a line of
    `text` and the word of its kind."""

    panel: str
    id: str
    title: str
    href: str = ""
    text: str = ""
    kind: str = ""

    def payload(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Search:
    """What a panel offers to the search: its items, and in `unread` the kinds it has not read, in its own words."""

    items: tuple[SearchItem, ...] = ()
    unread: tuple[str, ...] = ()


@dataclass(frozen=True)
class CardRow:
    """One row of a card of the home screen: its text, a state of `STATES`, where the shell opens it and a line of
    `detail`."""

    text: str
    state: str = "ok"
    href: str = ""
    detail: str = ""

    def __post_init__(self) -> None:
        if self.state not in STATES:
            raise ValueError(f"row state must be one of {', '.join(STATES)}, not {self.state!r}")

    def payload(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Card:
    """A card a panel gives the home screen: its title, its rows and, in `unread`, why something was not read. The shell
    draws it; nothing in it is markup."""

    title: str
    rows: tuple[CardRow, ...] = ()
    unread: str = ""


@dataclass(frozen=True)
class PortalContext:
    """What a panel may read about the request: the project root, its store, whether writes are off, the language the
    portal answers in and, under an embedding host, who is asking. An extension's panel gets no store."""

    root: str
    project: str
    store: Any = None
    read_only: bool = False
    extras: Mapping[str, Any] = field(default_factory=dict)
    caller: Caller | None = None
    language: str = DEFAULT


@dataclass(frozen=True)
class Action:
    """One named write of a panel: what runs on the JSON body and the role-policy action it is.

    An empty `action` is a write the role policy does not cover (configuration, deploy): the token, the Origin and
    `--read-only` still guard it, and an embedding host can grant it to nobody. `<extension>:<name>` is an action of an
    extension's own.

    `also` names the further actions the write itself checks, so the reads can say the person may not (`denied`)."""

    run: Run
    action: str = "capture"
    also: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "also", tuple(self.also))      # judged again on every write
        for extra in self.also:
            if extra not in ACTIONS and not _OWN_ACTION.fullmatch(extra):
                raise ValueError(f"a write's further action must be one of {', '.join(ACTIONS)}, not {extra!r}")
        if self.action and self.action not in ACTIONS and not _OWN_ACTION.fullmatch(self.action):
            raise ValueError(f"a write's action must be empty, one of {', '.join(ACTIONS)} or an extension's own "
                             f"`<extension>:<name>`, not {self.action!r}")


class Panel:
    """A screen of the portal. Subclass it, set the class attributes and override what the panel answers."""

    id: str = ""
    title: str = ""
    section: str = "overview"
    order: int = 100
    #: The screen module, served at `/screens/<id>.js`: True is the one in `assets/portal/shell/screens/`; an
    #: extension's panel names its own file, by absolute path.
    screen: bool | Path = False
    #: The stylesheet of an extension's screen, by absolute path, served at `/screens/<id>.css`.
    style: Path | None = None
    #: Where the panel's data comes from, shown on every screen.
    source: str = ""
    #: The CLI command equivalent to the screen, shown on every screen.
    cli: str = ""
    #: The name of the panel's icon in the shell's set (`js/kit.js` `ICONS`).
    icon: str = "panel"
    #: The entries of the side navigation; empty is one entry with the panel's own title and icon.
    links: tuple[Link, ...] = ()

    def available(self, ctx: PortalContext) -> str | None:  # noqa: ARG002 — the context a subclass reads
        """Why the panel cannot work in this project, or None when it can."""
        return None

    def summary(self, ctx: PortalContext) -> Summary:  # noqa: ARG002
        return Summary("ok", source=self.source)

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:  # noqa: ARG002
        return []

    def today(self, ctx: PortalContext) -> list[Event]:  # noqa: ARG002
        """What happened in the panel's front today, for the home screen."""
        return []

    def search(self, ctx: PortalContext) -> Search:  # noqa: ARG002
        """The items the panel lists for the search, from what it already holds: never a new read of its source."""
        return Search()

    def card(self, ctx: PortalContext) -> Card | None:  # noqa: ARG002
        """The panel's card of the home screen, or None for none."""
        return None

    def renew(self, ctx: PortalContext) -> None:
        """A person asked to read again: drop what an extension's panel keeps between reads. Quick, and reads nothing."""

    def reads(self) -> Mapping[str, Read]:
        """The named reads the server mounts under `/api/panels/<id>/<name>`."""
        return {}

    def writes(self) -> Mapping[str, Action]:
        """The named writes the server mounts under `POST /api/panels/<id>/<name>`."""
        return {}

    def describe(self) -> dict[str, Any]:
        """The panel's declaration for `/api/shell`."""
        return {
            "id": self.id,
            "title": self.title,
            "section": self.section,
            "order": self.order,
            "source": self.source,
            "cli": self.cli,
            "links": [asdict(link) for link in self.links or (Link("", self.title, self.icon),)],
            "reads": sorted(self.reads()),
            "writes": sorted(self.writes()),
            "screen": f"/screens/{self.id}.js" if self.screen else "",
        }


def check(panel: object, sections: tuple[str, ...] = SECTIONS) -> str | None:
    """Why `panel` breaks the contract, or None when it keeps it."""
    if not isinstance(panel, Panel):
        return f"{type(panel).__name__} is not a quenching.portal.panel.Panel"
    if not panel.id or not panel.id.replace("-", "").isalnum() or panel.id != panel.id.lower():
        return f"panel id {panel.id!r} must be lower-case letters, digits and dashes"
    if not panel.title:
        return f"panel {panel.id} has no title"
    if panel.section not in sections:
        return f"panel {panel.id}: section must be one of {', '.join(sections)}, not {panel.section!r}"
    return None


__all__ = [
    "ACTIONS", "SECTIONS", "STATES", "Action", "Caller", "Card", "CardRow", "Event", "InboxItem", "Link", "Metric",
    "NotSetUp", "Panel", "PortalContext", "Read", "Refused", "Request", "Run", "Search", "SearchItem", "Summary", "check", "heaviest", "weight",
]
