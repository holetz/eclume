"""Whether a repository still keeps its specs in a tracker, asked without opening that store."""
from __future__ import annotations

from quenching.common.config import TRACKER_STORES as TRACKERS
from quenching.common.config import config_name, load_config
from quenching.common.git import deadline, unattended
from quenching.specs.backends import TRACKER_ASK_S, config_refusal, named_backend
from quenching.specs.backends.base import BackendRefusal
from quenching.specs.backends.git import STORE_BRANCH, has_store_branch, open_git_backend
from quenching.specs.legacy.azure import open_azure_reader
from quenching.specs.legacy.github import open_github_reader


def open_reader(root: str, provider: str):
    """`(reader, refusal)` of the old store of `root` on `provider`, one of `TRACKERS`."""
    if provider == "github":
        return open_github_reader(root)
    from quenching.specs.config import load_config as load_specs   # config imports the backends
    return open_azure_reader(root, load_specs(root))


def _answer(in_use: bool, reason: str, provider: str | None, count: int | None = None) -> dict:
    return {"ok": True, "inUse": in_use, "provider": provider, "reason": reason, "count": count}


def _branch_ids(root: str) -> set[int] | None:
    """The spec ids of the store branch as the remote holds it now; None when a migration left its
    record there, which answers the question alone."""
    store, err = open_git_backend(root)
    if err:
        raise BackendRefusal(err)
    store.fetched_view()
    if store.migration_record() is not None:
        return None
    return {int(row["id"]) for row in store.list_specs()}


def _asks_azure(root: str) -> bool:
    """Whether the configuration says where the Azure store would be: it never opened without."""
    from quenching.specs.config import load_config as load_specs
    cfg = load_specs(root)
    return bool(cfg["azureStates"] and cfg["azurePlacement"].get("areaPath"))


def tracker_store(root: str) -> dict:
    """`{ok, inUse, provider, reason, count}`; `count` is null where no listing was needed. Raises
    `BackendRefusal` when the answer cannot be known."""
    envelope = load_config(root)
    if envelope["unparseable"]:
        name = config_name(envelope["path"])
        raise BackendRefusal({
            "code": "sp-config-unparseable", "exit": 2, "config": name,
            "message": f"{name} could not be read ({envelope['unparseable']}), so nobody can say "
                       "which store it names"})
    named = named_backend(envelope["document"])
    if named in TRACKERS:
        return _answer(True, "declared", named)
    refusal = config_refusal(root, envelope)
    if refusal:
        raise BackendRefusal(refusal)
    if named == "git":
        return _answer(False, "git", None)
    provider = envelope["provider"] if envelope["provider"] in TRACKERS else None
    if provider is None or provider == "azure-boards" and not _asks_azure(root):
        return _answer(False, "none", provider, 0)      # no store was ever opened from here
    held = _branch_ids(root) if _has_branch(root) else set()
    if held is None:
        return _answer(False, "migrated", provider)
    left = _tracker_ids(root, provider) - held
    return _answer(bool(left), "found" if left else "none", provider, len(left))


def undeclared_count(root: str, provider: str) -> int:
    """How many specs the tracker `provider` holds, for a repository that names no store; 0 when it
    has the store branch, which is then the store. Raises `BackendRefusal` when nobody can say."""
    if provider == "azure-boards" and not _asks_azure(root) or _has_branch(root):
        return 0
    return len(_tracker_ids(root, provider))


def left_behind(root: str) -> tuple[str, list[int]]:
    """`(tracker, ids)` of the specs the tracker of the host holds and the open store branch lacks, for
    `cq specs doctor`. Empty after a migration, whose record says that all of them moved, and when
    the tracker or the remote gave no answer: nothing depends on this one."""
    provider = load_config(root)["provider"]
    if provider not in TRACKERS or provider == "azure-boards" and not _asks_azure(root):
        return "", []
    try:
        with deadline(TRACKER_ASK_S), unattended():
            held = _branch_ids(root)
            return provider, [] if held is None else sorted(_tracker_ids(root, provider) - held)
    except BackendRefusal:
        return provider, []


def _tracker_ids(root: str, provider: str) -> set[int]:
    reader, err = open_reader(root, provider)
    if err:
        raise BackendRefusal(err)
    return {int(row["id"]) for row in reader.list_specs()}


def _has_branch(root: str) -> bool:
    """Whether the repository has the store branch. Raises when the remote gave no answer."""
    found = has_store_branch(root)
    if found is None:
        raise BackendRefusal({
            "code": "sp-git-fetch-failed", "exit": 2,
            "message": f"the remote did not say whether it has a `{STORE_BRANCH}` branch, so "
                       "nobody can say where the specs are",
            "remedy": "repair the access to `origin` and run it again, or declare `backend`"})
    return found
