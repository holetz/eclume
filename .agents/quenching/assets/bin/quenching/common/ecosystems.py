"""Which dependency ecosystems a repository declares, and where it names exact versions.

`cq toolchain outdated` asks about those versions and `cq security` says which ecosystems nothing
watches, so both read the same answer here. The read is static: it opens tracked files only.
"""
from __future__ import annotations

import json
import os
import posixpath
import re
import tomllib
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path

from quenching.common.deploy import PAYLOAD, read_manifest
from quenching.common.git import _git_run, path_text

UV, NPM, ACTIONS = "uv", "npm", "github-actions"

_LOCKS = {"uv.lock": UV, "package-lock.json": NPM, "npm-shrinkwrap.json": NPM}
# Declared, and read by no check of quenching.
_OTHERS = (
    ("poetry.lock", "poetry"), ("Pipfile", "pipenv"), ("requirements*.txt", "pip"),
    ("yarn.lock", "yarn"), ("pnpm-lock.yaml", "pnpm"), ("bun.lock*", "bun"),
    ("Cargo.toml", "cargo"), ("go.mod", "gomod"), ("Gemfile", "bundler"),
    ("composer.json", "composer"), ("pom.xml", "maven"), ("build.gradle*", "gradle"),
    ("*.csproj", "nuget"), ("*.tf", "terraform"), ("Dockerfile", "docker"),
    ("Dockerfile.*", "docker"),
)
_SIBLING_LOCKS = {"pyproject.toml": ("poetry.lock",),
                  "package.json": ("yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb")}
# Folders whose manifests are not the repository's own dependencies.
_FOREIGN = frozenset({"node_modules", "fixtures", "testdata", ".git", ".venv", ".worktrees"})
_USES = re.compile(r"""^\s*(?:-\s+)?["']?uses["']?\s*:\s*["']?"""
                   r"""([\w.-]+/[\w.-]+)(?:/[^@\s"']*)?@([^\s"'#]+)""", re.MULTILINE)
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


@dataclass
class Declared:
    """One ecosystem: the files that name exact versions, and what is declared without one."""

    exact: list[str] = field(default_factory=list)
    loose: list[str] = field(default_factory=list)


def read_toml(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _files(root: Path) -> list[str]:
    """The tracked files, or every file of a folder git tracks nothing in."""
    _code, out, _err = _git_run(str(root), "ls-files", "-z", raw=True)
    found = [path_text(name) for name in out.split("\0") if name]
    if not found:
        for folder, folders, names in os.walk(root):
            folders[:] = [name for name in folders if name not in _FOREIGN]
            here = Path(folder).relative_to(root)
            found += [(here / name).as_posix() for name in names]
    installed = (read_manifest(str(root)) or {}).get("files")
    installed = installed if isinstance(installed, dict) else {}
    payload = Path(PAYLOAD).as_posix() + "/"
    return sorted(name for name in found
                  if name not in installed and not name.startswith(payload)
                  and not _FOREIGN & set(name.split("/")[:-1]) and (root / name).is_file())


def _table(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _declares_dependencies(path: Path) -> bool:
    if path.name == "package.json":
        data = read_json(path)
        return any(_table(data.get(key)) for key in
                   ("dependencies", "devDependencies", "optionalDependencies"))
    data = read_toml(path)
    project = _table(data.get("project"))
    poetry = _table(_table(data.get("tool")).get("poetry"))
    return bool(project.get("dependencies") or project.get("optional-dependencies")
                or any(_table(data.get("dependency-groups")).values())
                or poetry.get("dependencies"))


def _members(root: Path, lock: str) -> set[str]:
    """The folders whose manifest this lock resolves, its own included."""
    base = posixpath.dirname(lock)
    inside = [""]
    if lock.endswith("uv.lock"):
        for package in read_toml(root / lock).get("package", []):
            source = _table(package.get("source"))
            inside += [str(source[key]) for key in ("virtual", "editable", "directory")
                       if key in source]
    else:
        inside += [key for key in _table(read_json(root / lock).get("packages"))
                   if "node_modules/" not in key]
    return {posixpath.normpath(posixpath.join(base, item or ".")) for item in inside}


def _under(folder: str, names: tuple[str, ...], tracked: set[str]) -> bool:
    """Whether one of `names` sits in `folder` or above it."""
    while True:
        if any(posixpath.normpath(posixpath.join(folder, name)) in tracked for name in names):
            return True
        if folder in {"", "."}:
            return False
        folder = posixpath.dirname(folder)


def action_uses(root: Path, path: str) -> list[tuple[str, str]]:
    """`(owner/repo, ref)` of every action one workflow uses; local and container ones have none."""
    try:
        return _USES.findall((root / path).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError):
        return []


def is_sha(ref: str) -> bool:
    return _SHA.fullmatch(ref) is not None


def declared(root: str | Path) -> dict[str, Declared]:
    """Every ecosystem the repository declares, by name."""
    root = Path(root)
    files = _files(root)
    tracked = set(files)
    found: dict[str, Declared] = {}

    def entry(name: str) -> Declared:
        return found.setdefault(name, Declared())

    members = {UV: set(), NPM: set()}
    for path in files:
        ecosystem = _LOCKS.get(posixpath.basename(path))
        if ecosystem:
            entry(ecosystem).exact.append(path)
            members[ecosystem] |= _members(root, path)
    for path in files:
        folder, name = posixpath.split(path)
        for pattern, ecosystem in _OTHERS:
            if fnmatch(name, pattern):
                entry(ecosystem).loose.append(path)
        if name in _SIBLING_LOCKS:
            ecosystem = NPM if name == "package.json" else UV
            if ((folder or ".") not in members[ecosystem]
                    and not _under(folder, _SIBLING_LOCKS[name], tracked)
                    and _declares_dependencies(root / path)):
                entry(ecosystem).loose.append(path)
        if (fnmatch(path, ".github/workflows/*.y*ml")
                or name in {"action.yml", "action.yaml"}):
            uses = action_uses(root, path)
            if any(is_sha(ref) for _slug, ref in uses):
                entry(ACTIONS).exact.append(path)
            for use in sorted({f"{slug}@{ref}" for slug, ref in uses if not is_sha(ref)}):
                entry(ACTIONS).loose.append(f"{path}: {use}")
    return dict(sorted(found.items()))
