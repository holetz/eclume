"""Discover CI definitions that invoke the proof gate.

CI detection is intentionally pattern-based and read-only. It reports which provider file was
seen, the lines that run the declared `ci` scope or a known test runner, and whether an
order-randomizing option is present. It never executes a workflow or a test runner.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from quenching.common.azure_yaml import find_pipelines
from quenching.proof.model import CIInvocation


def _relative(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _candidates(root: Path) -> list[tuple[Path, str, list[Path]]]:
    """`(file, provider, the files it includes)`: an Azure pipeline runs what its templates hold."""
    result: list[tuple[Path, str, list[Path]]] = []
    workflows = root / ".github" / "workflows"
    if workflows.is_dir():
        result.extend((path, "github-actions", []) for path in sorted(workflows.rglob("*.y*ml")))
    for path, provider in (
        (root / ".gitlab-ci.yml", "gitlab-ci"),
        (root / ".gitlab-ci.yaml", "gitlab-ci"),
        (root / ".pre-commit-config.yaml", "pre-commit"),
        (root / ".pre-commit-config.yml", "pre-commit"),
        (root / ".circleci" / "config.yml", "circleci"),
        (root / "bitbucket-pipelines.yml", "bitbucket"),
        (root / "Jenkinsfile", "jenkins"),
    ):
        if path.is_file():
            result.append((path, provider, []))
    result.extend((root / name, "azure-pipelines", [root / template for template in templates])
                  for name, templates in find_pipelines(root).items())
    return result


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _without_comments(text: str) -> str:
    """Drop comments, erring on the side of seeing a gate: a line with a quote is kept whole."""
    lines: list[str] = []
    for line in text.splitlines():
        if line.lstrip().startswith(("#", "//")):
            continue
        quoted = "'" in line or '"' in line
        lines.append(line if quoted else re.split(r"\s#", line, maxsplit=1)[0])
    return "\n".join(lines)


# Where a command starts on a CI line: the line itself, a YAML key or list item, a shell separator,
# an opening quote, or a wrapper that runs what follows. It keeps `npm install jest` out.
_AT_COMMAND = (r"(?:^|[:&;|(]\s+|[&;|('\"]\s*|^-\s+|\./|vendor/bin/"
               r"|(?<![\w-])(?:npx|bundle exec|uv run|poetry run|yarn|pnpm|bun run)\s+"
               r"|(?<![\w-])\w+=\S*\s+)")


def _commands(*runners: str) -> re.Pattern[str]:
    return re.compile(_AT_COMMAND + "(?:" + "|".join(runners) + r")(?![\w-])")


# The runners by language. In a Python project only the first group, the Python words below and the
# declared `ci` scope are the gate; in a project of another language every runner is.
_PYTHON_RUNNERS = _commands(
    r"(?:tox|nox)",
    r"python3?\s+-m\s+unittest",
    r"(?:python3?\s+)?(?:\./)?manage\.py\s+test",
)
_OTHER_RUNNERS = _commands(
    r"(?:npm|pnpm|yarn|bun)(?:\s+run)?\s+(?:test|t)",                       # Node
    r"(?:jest|vitest|mocha|rspec|phpunit|ctest)",
    r"(?:go|dotnet|cargo|mix|bazel|deno|rails|ng)\s+test",
    r"cargo\s+nextest",
    r"(?:mvnw?|gradlew?)(?:\s+\S+)*?\s+(?:\S*:)?(?:test|verify|check|package|install|deploy|build)",
    r"(?:make\s+(?:test|check)|rake\s+(?:test|spec))",
)
_PYTHON_WORDS = ("cq proof", "proof doctor", "proof ratchet", "proof gate", "pytest", "coverage run")
_SKIPS_TESTS = re.compile(r"skiptests|maven\.test\.skip|\s-x\s+test(?![\w-])", re.IGNORECASE)
_RANDOM_FLAGS = re.compile(
    r"(?<!\S)(?:-shuffle[= ](?:on|\d+)|--randomize(?![\w-])|--sequence\.shuffle"
    r"|--order[= ]rand(?:om)?(?![\w-])|--order-by[= ]random|-Z\s*shuffle)|runOrder=random")


def _declared(command: str | None) -> re.Pattern[str] | None:
    """The declared `ci` scope as a whole command, ignoring spacing and leading assignments."""
    words = (command or "").split()
    while words and re.match(r"\w+=", words[0]):
        words = words[1:]
    if not words:
        return None
    return re.compile(r"(?<![\w./-])" + r"\s+".join(map(re.escape, words)) + r"(?![\w./-])")


def _runs(line: str, runners: re.Pattern[str]) -> bool:
    return bool(runners.search(line)) and not _SKIPS_TESTS.search(line)


def _proof_lines(text: str, declared: re.Pattern[str] | None, python: bool) -> list[str]:
    lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        lowered = stripped.lower()
        if (any(token in lowered for token in _PYTHON_WORDS)
                or (declared and declared.search(stripped))
                or _runs(stripped, _PYTHON_RUNNERS)
                or (not python and _runs(stripped, _OTHER_RUNNERS))):
            lines.append(stripped)
    return lines


def _randomizes(text: str, python: bool) -> bool:
    lowered = text.lower()
    return any(token in lowered for token in (
        "pytest-randomly", "--random-order", "--randomly-seed", "random_order", "random-order",
    )) or (not python and bool(_RANDOM_FLAGS.search(text)))


def discover_ci(repo_root: str, proof_root: str | None = None,
                ci_command: str | None = None,
                runner: str = "other") -> tuple[CIInvocation, ...]:
    """Return deterministic CI invocation rows, including files that do not invoke proof."""
    root = Path(repo_root)
    declared = _declared(ci_command)
    python = runner != "other"
    result: list[CIInvocation] = []
    for path, provider, included in _candidates(root):
        text = _without_comments("\n".join(_text(part) for part in [path, *included]))
        lines = _proof_lines(text, declared, python)
        command = " | ".join(lines)
        result.append(CIInvocation(
            path=_relative(path, root),
            provider=provider,
            command=command,
            runs_gate=bool(lines),
            randomizes_order=_randomizes(text, python),
            other_language=python and any(_runs(line.strip(), _OTHER_RUNNERS)
                                          for line in text.splitlines()),
        ))
    return tuple(sorted(result, key=lambda item: item.path))
