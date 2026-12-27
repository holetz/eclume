"""`tracker-store` — whether this repository still keeps its specs in a tracker.

Exit 1 while it does, 0 when it does not, 2 when nobody can say. An error nobody foresaw is 2 as
well, by the guard `_no_answer` of `assets/bin/cq`, which covers the whole command. It opens no spec store, so it also answers
where every other verb refuses one."""
from __future__ import annotations

from quenching.specs.backends.base import BackendRefusal
from quenching.specs.commands.output import Emitter
from quenching.specs.legacy.probe import tracker_store

SAID = {
    "declared": "the configuration names {provider} as the store of the specs",
    "found": "{provider} holds {count} spec(s) the `quenching` branch does not",
    "git": "the configuration names the git store",
    "migrated": "the `quenching` branch records that the specs were moved to it",
    "none": "no spec was found in a tracker",
}


def cmd_tracker_store(args, root: str, out: Emitter) -> int:
    try:
        answer = tracker_store(root)
    except BackendRefusal as refused:
        return out.emit_err(args.json, {**refused.err, "exit": 2})
    said = SAID[answer["reason"]].format(**answer)
    if answer["inUse"]:
        said += "\nmove them with: cq specs migrate --to git --write"
    out.emit(args.json, answer, f"tracker store in use: {'yes' if answer['inUse'] else 'no'} — "
                                + said)
    return 1 if answer["inUse"] else 0
