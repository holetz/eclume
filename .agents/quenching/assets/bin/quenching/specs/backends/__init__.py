"""The spec store, and the one factory that opens it: the `quenching` branch, in every repository.

`open_backend` and its cache live in the package `__init__` because they are the package's
whole public surface: every caller wants `from quenching.specs.backends import open_backend`.

This is therefore the one directory under `quenching/` that is a regular package rather than a
PEP 420 namespace one — an `__init__.py` that carries the factory, never an empty file added
for its own sake."""
from __future__ import annotations

import contextlib
import time

from quenching.common.config import (CONFIG_FILE, TRACKER_STORES, alias_remedy, config_name,
                                     enclosing_repository, load_config, posix_path,
                                     store_declaration)
from quenching.common.git import deadline, unattended
from quenching.common.output import say as print, shell_line, stderr
from quenching.specs.backends.base import BackendRefusal, SpecBackend
from quenching.specs.backends.git import STORE_BRANCH, GitBackend, open_git_backend


_BACKEND_CACHE: dict[str, SpecBackend] = {}
#: The refusal of a store that did not open for the guarded command now running, by root.
_SHUT: dict[str, dict] = {}


def backend_root(root: str, cfg: dict) -> str | None:
    """External backends keep their canonical documents outside the local filesystem."""
    return None


def reset_listing_cache() -> None:
    """Drop the full listing every cached backend holds, keeping the backends themselves — except
    one whose repository may still have its specs in a tracker, which the next command asks again.

    A one-shot CLI process lists once per command; a long-lived server dispatches many commands
    in one process, and what another process wrote (the CLI, another worktree) would never
    show. The server calls this before each verb, so the listing lives within one command."""
    for root, backend in list(_BACKEND_CACHE.items()):
        if getattr(backend, "undecided", None):
            backend.undecided = None
            del _BACKEND_CACHE[root]
        invalidate = getattr(backend, "_invalidate", None)
        if callable(invalidate):
            invalidate()


def named_backend(document: dict | None) -> str | None:
    """The backend a repository file names, or None."""
    name = (document or {}).get("backend")
    return name.strip() or None if isinstance(name, str) else None


def held_store(root: str) -> bool:
    """Whether this process holds the git store of `root` open: its verbs go on writing there
    whatever the file says now."""
    return isinstance(_BACKEND_CACHE.get(root), GitBackend)


@contextlib.contextmanager
def opened_once(root: str, guarded: bool):
    """For the length of one command. A guarded write opens its store here, before the role check,
    and gets the configuration to judge: the one read that opened the store. A store that did not
    open stays shut until the command ends, so a file that comes back after the check opens none.
    Yields None, the check reading the configuration itself, when the store was already open."""
    if not guarded or root in _BACKEND_CACHE:
        yield None
        return
    from quenching.specs.config import load_config as load_policy   # config imports this package
    envelope, cfg = load_config(root), None
    try:
        _, refusal = open_backend(root, envelope)
        cfg = load_policy(root, envelope=envelope)
    except BackendRefusal as refused:
        refusal = refused.err
    if refusal:
        _SHUT[root] = refusal
    try:
        yield cfg
    finally:
        _SHUT.pop(root, None)


def config_refusal(root: str, cfg: dict) -> dict | None:
    """Why no store can be named from the configuration `cfg` (the envelope) of `root`, or None."""
    nested = enclosing_repository(root)
    if nested:
        repository, enclosing = map(posix_path, nested)
        return {
            "code": "sp-store-nested-repository", "exit": 2,
            "repository": repository, "enclosing": enclosing,
            "message": f"{repository} declares no {posix_path(CONFIG_FILE)} and sits inside another "
                       f"repository, {enclosing}, whose store is not its own — no spec was read or "
                       "written",
            "remedy": f"declare {posix_path(CONFIG_FILE)} in {repository}, or pass "
                      f"{shell_line(['--root', enclosing])} to act on the enclosing repository",
        }
    if cfg.get("providerRefusal"):
        # An unknown configuration provider leaves the envelope empty: what it names is never read.
        return cfg["providerRefusal"]
    declared = cfg.get("unknownBackend")
    raw_backend = cfg.get("data", {}).get("backend")
    if not declared and isinstance(raw_backend, str) and raw_backend.strip() \
            and raw_backend.strip() not in (*TRACKER_STORES, "git"):
        declared = raw_backend.strip()
    if declared:
        if declared == "files":
            return {
                "code": "sp-backend-removed", "exit": 2, "backend": declared,
                "message": "backend 'files' was removed: the only spec store is `git` — no local store "
                           "was created",
            }
        return {
            "code": "sp-config-unknown-backend", "exit": 2, "backend": declared,
            "message": f"backend '{declared}' is not supported: the only spec store is `git`",
        }
    return None


def provider_refusal(root: str, cfg: dict) -> dict:
    """The refusal of a move from a tracker in a repository whose host is none of the known ones."""
    provider = cfg.get("unknownProvider") or "no recognized repository provider"
    remedy = alias_remedy(root) if cfg.get("unknownProvider") else ""
    return {
        "code": "sp-provider-unknown", "exit": 2, "provider": provider,
        "message": f"repository provider '{provider}' is not recognized; supported "
                   "providers are GitHub and Azure DevOps — no spec was read or written"
                   + (f"; {remedy}" if remedy else ""),
        **({"remedy": remedy} if remedy else {}),
    }


MOVE = shell_line(["cq", "specs", "migrate", "--to", "git"])


def retired_refusal(tracker: str, name: str, left: int | None = None) -> dict:
    """The refusal of a repository whose specs are in `tracker`: its file `name` names it, or names
    no store and `left` specs were found there."""
    why = f"{name} names `{tracker}` as the spec store" if left is None else \
        f"{name} names no spec store, there is no `{STORE_BRANCH}` branch, and `{tracker}` holds " \
        f"{left} spec(s)"
    return {"code": "sp-store-tracker-retired", "exit": 2, "backend": tracker,
            "message": f"{why}; quenching keeps specs only on the `{STORE_BRANCH}` branch of the "
                       f"repository, so no spec was read or written; move them with `{MOVE}`",
            "remedy": f"preview the move with `{MOVE}`, then run it with `--write`; if another clone "
                      f'already moved the specs, setting `"backend": "git"` in {name} is enough'}


#: How long the tracker of an undeclared store may take to answer, and how long the answer is kept.
TRACKER_ASK_S, TRACKER_ANSWER_S = 20.0, 60.0
#: Root -> `(when, refusal)` of the last answer; the refusal is {} when the tracker holds no spec.
_ANSWERS: dict[str, tuple[float, dict]] = {}


def _ask_tracker(root: str, envelope: dict, store: GitBackend) -> dict:
    """What a repository that names no store may still have in the tracker of its host: {} when
    nothing, `sp-store-tracker-retired` when specs are there, `sp-store-tracker-unknown` when nobody
    could say. A clone that holds the store branch asks nobody."""
    if envelope.get("provider") not in TRACKER_STORES or store.has_local_ref():
        return {}
    asked, refusal = _ANSWERS.get(root, (None, {}))
    if asked is not None and time.monotonic() - asked < TRACKER_ANSWER_S:
        return refusal
    from quenching.specs.legacy.probe import undeclared_count   # it imports this module, and seldom runs
    provider, name = envelope["provider"], posix_path(config_name(envelope.get("path")))
    try:
        with deadline(TRACKER_ASK_S), unattended():
            left = undeclared_count(root, provider)
        refusal = retired_refusal(provider, name, left) if left else {}
    except BackendRefusal as refused:
        refusal = {"code": "sp-store-tracker-unknown", "exit": 2, "backend": provider,
                   "message": f"{name} names no spec store and `{provider}` did not say whether it "
                              f"still holds specs ({refused.err['message']}), so nothing was written",
                   "remedy": f"repair that access and run it again, or, when no spec was ever kept "
                             f'there, declare `"backend": "git"` in {name}'}
    _ANSWERS[root] = time.monotonic(), refusal
    return refusal


def open_backend(root: str, envelope: dict | None = None) -> tuple[SpecBackend | None, dict]:
    """Open the spec store of the repository, its `quenching` branch, or return a refusal.

    Memoised per root because resolving it reads the config from disk, and a single command
    asks for it more than once. The cache holds the backend, and a backend may hold a full
    listing: `reset_listing_cache` drops it between the commands of a long-lived process.
    `envelope` is the configuration already read (`opened_once`)."""
    if root in _BACKEND_CACHE:
        return _BACKEND_CACHE[root], {}
    if root in _SHUT:
        return None, _SHUT[root]
    cfg = load_config(root) if envelope is None else envelope
    refusal = config_refusal(root, cfg)
    if refusal:
        return None, refusal
    document = cfg.get("document")
    declared = store_declaration(document)
    if declared == "tracker":
        return None, retired_refusal(named_backend(document), posix_path(config_name(cfg.get("path"))))
    store, err = open_git_backend(root)
    if err:
        return None, err
    store.undecided = None
    if declared == "undeclared" and (refusal := _ask_tracker(root, cfg, store)):
        if refusal["code"] == "sp-store-tracker-retired":
            return None, refusal
        store.undecided = refusal           # reads go on; `write_blocker` and every write refuse
        print(f"warning: {refusal['message']}; {refusal['remedy']}", file=stderr())
    from quenching.specs.config import remember_opening_file   # config imports this package
    remember_opening_file(root, cfg)
    _BACKEND_CACHE[root] = store
    return store, {}
