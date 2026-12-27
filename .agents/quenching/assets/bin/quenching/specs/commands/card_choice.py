"""`card-choice` — whether a person still has to say if the specs of this repository keep their cards.

Exit 1 while the choice is owed, 0 when it is not, 2 when the store is refused or cannot be read."""
from __future__ import annotations

from quenching.specs.backends.base import BackendRefusal
from quenching.specs.cards import card_choice
from quenching.specs.commands.output import Emitter

SAID = {
    "undeclared": "{count} spec(s) have a tracker card and `specs.card.provider` is not declared: "
                  "declare `github` to keep the cards, or `none` to stop them",
    "declared": "`specs.card.provider` is declared as {provider}",
    "no-github": "`origin` is not a GitHub repository",
    "no-card": "no spec has a tracker card",
}


def cmd_card_choice(args, root: str, out: Emitter) -> int:
    try:
        answer = card_choice(root)
    except BackendRefusal as refused:
        return out.emit_err(args.json, {**refused.err, "exit": 2})
    out.emit(args.json, {"ok": True, **answer},
             f"card choice owed: {'yes' if answer['owed'] else 'no'} — "
             + SAID[answer["reason"]].format(**answer))
    return 1 if answer["owed"] else 0
