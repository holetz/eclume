"""The portal's language: `shared.portal.language` read and checked.

The portal answers in what `read` accepts and `cq doctor` prints the `problem` it found, so both say the same thing
about a value that is not supported. The words are the portal's own (`quenching/portal/words.py`)."""
from __future__ import annotations

from dataclasses import dataclass

from quenching.common.config import load_config, namespace

KEY = "shared.portal.language"
#: The languages the portal has words in; the first is the one of a project that declares none.
LANGUAGES = ("pt-BR", "en")
DEFAULT = LANGUAGES[0]


@dataclass(frozen=True)
class Language:
    """What the project declares: `code` is always supported, `problem` says why the declared value is not."""

    code: str = DEFAULT
    declared: bool = False
    problem: str = ""


def read(root: str) -> Language:
    """The language the repository at `root` declares; an unsupported value is explained and the default is used."""
    portal = namespace(load_config(root, detect_provider_info=False), "shared").get("portal")
    value = portal.get("language") if isinstance(portal, dict) else None
    if value is None:
        return Language()
    if value in LANGUAGES:
        return Language(value, True)
    return Language(DEFAULT, True, f"{KEY} takes one of {', '.join(LANGUAGES)}; {DEFAULT} is used")


def line(language: Language) -> str:
    """The doctor's one line about a declared language."""
    return f"portal language: {language.problem or language.code}"
