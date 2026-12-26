"""Ask each ecosystem's own source which versions exist and which are vulnerable.

A request carries package names and versions, nothing else of the repository: npm runs over a
throwaway lock rebuilt from them, and OSV gets them one by one. A name another registry serves, or
one whose registry cannot be told, is not sent and is named so. Nothing in the target is written.
What a source could not answer comes back as a reason, never as an empty answer.
"""
from __future__ import annotations

import contextlib
import http.client
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import cmp_to_key
from itertools import groupby
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import quote, urlsplit

from quenching.common.ecosystems import action_uses, is_sha, read_json, read_toml
from quenching.common.git import run_network
from quenching.common.remote import without_credentials
from quenching.specs.selective import SEVERITIES

OSV = "https://api.osv.dev/v1"
PYPI = "https://pypi.org/"
NPMJS = "registry.npmjs.org/"
TIMEOUT_S = 120
OSV_BATCH = 1000
PARALLEL = 8
UNKNOWN = "unknown"

_PYPI_NAME = re.compile(r"[A-Za-z0-9](?:[\w.-]*[A-Za-z0-9])?", re.ASCII)
_NPM_NAME = re.compile(r"(?:@[a-z0-9~][\w.~-]*/)?[a-z0-9~_][\w.~-]*", re.ASCII | re.IGNORECASE)


class Unanswered(Exception):
    """A source that gave no answer; the text is the reason shown to the person."""


@dataclass
class Answer:
    updates: list[dict[str, Any]] = field(default_factory=list)
    vulnerabilities: list[dict[str, Any]] = field(default_factory=list)
    not_compared: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    def add(self, other: "Answer") -> None:
        for name in vars(self):
            getattr(self, name).extend(getattr(other, name))


def _not_asked(answer: Answer, lock: str, names: Iterable[str], why: str) -> None:
    """Name the packages nothing was sent about: the ecosystem is not measured without them."""
    if names := sorted(names):
        answer.not_compared += [f"{lock}: {name} ({why})" for name in names]
        answer.reasons.append(f"{len(names)} package(s) of {lock} not asked about, {why}: "
                              f"{', '.join(names[:5])}{', ...' if names[5:] else ''}")


# --- versions -----------------------------------------------------------------------------------

_VERSION = re.compile(r"v?(\d{1,99}(?:\.\d{1,99})*)([^!]*)", re.ASCII)   # int() refuses thousands
_PRERELEASE = re.compile(r"-|[._]?(?:a|b|c|rc|alpha|beta|pre|preview|dev)[.\d]*(?![a-z])", re.IGNORECASE)
_SEMVER = re.compile(r"-[0-9a-z-]+(?:\.[0-9a-z-]+)*", re.ASCII | re.IGNORECASE)
_SUFFIX = re.compile(rf"|{_SEMVER.pattern}|[._]?(?:a|b|c|rc|alpha|beta|pre|preview|dev)[.\d]*"
                     r"|\.?post\d+", re.ASCII | re.IGNORECASE)
_VERSION_TAG = re.compile(r"v?\d+(?:\.\d+)*", re.ASCII)
Key = tuple[tuple[int, ...], bool, int]


def version_key(text: str) -> Key | None:
    """`(numbers, is stable, post release)`, ordered as versions are; None when it is not one."""
    match = _VERSION.fullmatch(text.strip())
    if not match:
        return None
    numbers = [int(part) for part in match.group(1).split(".")]
    while numbers and numbers[-1] == 0:
        numbers.pop()
    post = re.match(r"\.?post(\d+)", match.group(2))
    return tuple(numbers), not _PRERELEASE.match(match.group(2)), int(post.group(1)) if post else 0


def _precedence(suffix: str) -> list[tuple]:
    """A SemVer pre-release, by identifier: numbers by value, and below any word."""
    return [(0, len(part.lstrip("0")), part.lstrip("0")) if part.isdigit() else (1, 0, part)
            for part in suffix[1:].split(".")]


def order(one: str, other: str) -> int | None:
    """-1, 0 or 1 as `one` comes before, with or after `other`; None when this cannot tell."""
    keys, suffixes = [], []
    for text in (one, other):
        match, key = _VERSION.fullmatch(text.strip()), version_key(text)
        suffix = match.group(2).partition("+")[0] if match else ""   # build metadata has no order
        if key is None or not _SUFFIX.fullmatch(suffix):
            return None
        keys.append(key)
        suffixes.append(suffix)
    if keys[0] == keys[1] and suffixes[0] != suffixes[1]:
        if not all(map(_SEMVER.fullmatch, suffixes)):
            return None
        keys = [_precedence(suffix) for suffix in suffixes]
    return (keys[0] > keys[1]) - (keys[0] < keys[1])


def level(current: Key, target: Key) -> str:
    """How far apart two versions are; a part one of them omits is a zero."""
    parts = [(*key[0], 0, 0)[:2] for key in (current, target)]
    return ("major" if parts[0][0] != parts[1][0] else
            "minor" if parts[0][1] != parts[1][1] else "patch")


def proposals(current: str, published: Iterable[str]) -> list[dict[str, str]]:
    """The newest stable version within the current major, and the newest beyond it."""
    now = version_key(current)
    if now is None:
        raise Unanswered(f"version `{current}` cannot be compared")
    newer = sorted((key, text) for text in set(published)
                   if (key := version_key(text)) and key[1] and key > now)
    rows = []
    for beyond in (False, True):
        found = [(key, text) for key, text in newer if (level(now, key) == "major") is beyond]
        if found:
            key, text = found[-1]
            rows.append({"current": current, "target": text, "level": level(now, key)})
    return rows


# --- processes and requests ---------------------------------------------------------------------

def run(argv: list[str], cwd: str, *, stdin: str = "",
        env: dict[str, str] | None = None) -> tuple[int, str, str]:
    """Exit, stdout and stderr of one tool; `Unanswered` when it is missing or never returns."""
    program = shutil.which(argv[0])
    if program is None:
        raise Unanswered(f"`{argv[0]}` is not installed")
    try:
        done = run_network([program, *argv[1:]], timeout=TIMEOUT_S, input=stdin.encode("utf-8"),
                           cwd=cwd, env={**os.environ, **(env or {})})
    except subprocess.TimeoutExpired:
        raise Unanswered(f"`{' '.join(argv[:2])}` gave no answer in {TIMEOUT_S} s") from None
    except OSError as failed:
        raise Unanswered(f"`{argv[0]}` could not run: {failed}") from None
    return (done.returncode, done.stdout.decode("utf-8", "replace"),
            done.stderr.decode("utf-8", "replace"))


def _said(text: str) -> str:
    """A tool's own words on one line, without credentials."""
    return " ".join(without_credentials(text).split())[:240] or "no message"


def _json(text: str, source: str) -> Any:
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        raise Unanswered(f"{source} answered something that is not JSON") from None


class _OwnHost(urllib.request.HTTPRedirectHandler):
    """Follows a redirect inside the host that was asked, and no other: its answer is trusted."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        asked, to = urlsplit(req.full_url), urlsplit(newurl)
        if (asked.scheme, asked.netloc.lower()) != (to.scheme, to.netloc.lower()):
            raise OSError(f"it redirects to another host, {_said(to.netloc)}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def request(path: str, body: dict | None = None, *, deadline: float) -> Any:
    """One OSV call, answered whole before `deadline`. A socket timeout starts again at every byte,
    so the call runs in a thread that is left behind when the time is up."""
    late = Unanswered(f"OSV gave no complete answer in {TIMEOUT_S} s")
    left = deadline - time.monotonic()
    if left <= 0:
        raise late
    asked = urllib.request.Request(
        OSV + path, data=None if body is None else json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    said: list[bytes | Exception] = []

    def ask() -> None:
        try:
            with urllib.request.build_opener(_OwnHost).open(asked, timeout=left) as answer:
                text = b""
                while part := answer.read1(1 << 16):
                    if time.monotonic() > deadline:
                        return
                    text += part
            said.append(text)
        except (OSError, http.client.HTTPException, ValueError) as failed:
            said.append(failed)

    worker = threading.Thread(target=ask, daemon=True)
    worker.start()
    worker.join(left)
    if not said:
        raise late
    if isinstance(said[0], Exception):
        raise Unanswered(f"OSV did not answer: {said[0]}")
    return _json(said[0].decode("utf-8", "replace"), "OSV")


def _each(items: Iterable[Any], ask: Callable[[Any], Any], reasons: list[str]) -> list[Any]:
    """`ask` over every item, a few at a time; one that is unanswered leaves its reason."""
    def guarded(item):
        try:
            return ask(item), None
        except Unanswered as failed:
            return None, str(failed)
    with ThreadPoolExecutor(PARALLEL) as pool:
        answers = list(pool.map(guarded, items))
    reasons += [reason for _value, reason in answers if reason is not None]
    return [value for value, reason in answers if reason is None]


# --- OSV ----------------------------------------------------------------------------------------

def _package_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _part(holder: dict, key: str, kind: type, items: type | None = None) -> Any:
    """One field of an OSV answer in its documented type, empty when absent."""
    value = holder.get(key, kind())
    if not isinstance(value, kind) or (items and not all(isinstance(item, items) for item in value)):
        raise Unanswered(f"OSV answered a `{key}` outside its documented shape")
    return value


def _checked(record: Any, name: str) -> dict:
    """The record OSV was asked for, with every field this check reads in its documented type."""
    if not isinstance(record, dict) or record.get("id") != name:
        raise Unanswered(f"OSV did not answer with the record of {_said(name)}")
    _part(record, "withdrawn", str)
    _part(record, "aliases", list, str)
    _part(record, "database_specific", dict)
    for item in _part(record, "affected", list, dict):
        for key in ("ecosystem", "name"):
            _part(_part(item, "package", dict), key, str)
        _part(item, "versions", list, str)
        for span in _part(item, "ranges", list, dict):
            events = _part(span, "events", list, dict)
            if span.get("type") != "GIT" and (
                    not any("introduced" in event for event in events)
                    or not all([str] == [type(text) for text in event.values()] for event in events)):
                raise Unanswered("OSV answered `events` outside their documented shape")
    return record


def _span(version: str, events: list[dict]) -> tuple[bool, str | None]:
    """Whether one range holds `version`, and the version that ends it. The events come in any
    order, and one that cannot be placed never clears it.

    An end closes the interval that is open where it is met. One that meets none open contradicts the
    events before it, and what lies between it and the end before it counts as held."""
    marks = [(kind, text, order(version, text)) for event in events for kind, text in event.items()]
    past = [(kind, text) for kind, text, place in marks
            if (kind == "introduced" and (place != -1 or text == "0"))
            or (kind == "fixed" and place in (0, 1)) or (kind == "last_affected" and place == 1)]
    beyond = [(kind, text) for kind, text, place in marks if place == -1 and (kind, text) not in past]
    unsure = any(kind == "introduced" and place is None for kind, _text, place in marks)

    def compare(one: tuple[str, str], other: tuple[str, str]) -> int:
        nonlocal unsure
        if "0" in (one[1], other[1]):   # before every version
            return (other[1] == "0") - (one[1] == "0")
        place = order(one[1], other[1])
        unsure = unsure or place is None
        return place or 0

    past.sort(key=cmp_to_key(compare))
    held = False
    for _version, group in groupby(past, key=cmp_to_key(compare)):
        # At one version `fixed` comes first, then the start, then a `last_affected` that closes that
        # start, unless there was an earlier interval for it to close.
        kinds = {kind for kind, _text in group}
        held = "introduced" in kinds and not (
            "last_affected" in kinds and ("fixed" in kinds or not held))
    if beyond and not held:
        near = min(beyond, key=cmp_to_key(lambda one, other: order(one[1], other[1]) or 0))[1]
        kinds = {kind for kind, text in beyond if text == near or order(text, near) == 0}
        held = "fixed" in kinds or kinds == {"last_affected"}
    held = held or any(kind == "last_affected" and place == 0 for kind, _text, place in marks)
    if not held and not (unsure and any(kind == "introduced" for kind, _text in past)):
        return False, None
    ahead = [(text, kind) for kind, text, place in marks
             if (kind == "fixed" and place == -1) or (kind == "last_affected" and place in (-1, 0))]
    text, kind = min(ahead, key=cmp_to_key(lambda one, other: order(one[0], other[0]) or 0),
                     default=(None, ""))
    return True, text if kind == "fixed" else None


def _reach(record: dict, ecosystem: str, name: str, version: str) -> tuple[bool, str | None]:
    """Whether the record's own ranges hold `version`, and the version that fixes it. A record that
    names the package in no way this reads holds every version."""
    hit, fixed, named = False, None, False
    for item in record.get("affected") or []:
        package = item.get("package") or {}
        if (package.get("ecosystem") != ecosystem
                or _package_name(str(package.get("name"))) != _package_name(name)):
            continue
        named, listed = True, set(item.get("versions") or [])
        spans = [span for span in item.get("ranges") or [] if span.get("type") != "GIT"]
        hit = hit or not (listed or spans) or bool({version, version.removeprefix("v")} & listed)
        for span in spans:
            holds, ends = _span(version, span.get("events") or [])
            hit, fixed = hit or holds, fixed or ends
    return hit or not named, fixed


def _severity(said: object) -> str:
    text = str(said or UNKNOWN).lower()
    text = {"medium": "moderate"}.get(text, text)
    return text if text in SEVERITIES else UNKNOWN


def _osv_severity(record: dict) -> str:
    return _severity((record.get("database_specific") or {}).get("severity"))


def _osv_rows(name: str, version: str, records: list[dict], ecosystem: str) -> list[dict]:
    """One row per vulnerability: the databases OSV gathers name the same one by alias."""
    rows: list[dict] = []
    for record in sorted(records, key=lambda item: (not item["id"].startswith("GHSA-"), item["id"])):
        fixed = _reach(record, ecosystem, name, version)[1]
        names = {record["id"], *(record.get("aliases") or [])}
        same = next((row for row in rows if names & {row["id"], *row["aliases"]}), None)
        if same is None:
            rows.append({"id": record["id"], "name": name, "current": version,
                         "severity": _osv_severity(record), "fixedIn": fixed,
                         "aliases": sorted(names - {record["id"]}),
                         "url": f"https://osv.dev/vulnerability/{record['id']}"})
            continue
        same["aliases"] = sorted({*same["aliases"], *names} - {same["id"]})
        same["fixedIn"] = same["fixedIn"] or fixed
        if same["severity"] == UNKNOWN:
            same["severity"] = _osv_severity(record)
    return rows


def osv_records(queries: list[dict]) -> list[list[dict]]:
    """The full records of each query, in order. Any call that fails, or answers outside the
    documented shape, leaves them all unanswered; so does the deadline they share."""
    deadline = time.monotonic() + TIMEOUT_S
    turned: set[tuple[int, str]] = set()
    found: list[list[str]] = [[] for _ in queries]
    pending = [(position, query) for position, query in enumerate(queries)]
    while pending:
        batch, pending = pending[:OSV_BATCH], pending[OSV_BATCH:]
        said = request("/querybatch", {"queries": [query for _, query in batch]}, deadline=deadline)
        results = _part(said if isinstance(said, dict) else {}, "results", list, dict)
        if len(results) != len(batch):
            raise Unanswered("OSV did not answer about every package it was asked about")
        for (position, query), result in zip(batch, results):
            if set(result) - {"vulns", "next_page_token"}:   # an error in the place of an answer
                raise Unanswered("OSV answered a package outside its documented shape")
            for item in _part(result, "vulns", list, dict):
                if not _part(item, "id", str):
                    raise Unanswered("OSV named a vulnerability without its id")
                found[position].append(item["id"])
            if token := _part(result, "next_page_token", str):
                if (position, token) in turned:
                    raise Unanswered("OSV answered the same page twice")
                turned.add((position, token))
                pending.append((position, {**query, "page_token": token}))
    reasons: list[str] = []
    wanted = sorted({name for names in found for name in names})
    records = {item["id"]: item for item in
               _each(wanted, lambda name: _checked(
                   request(f"/vulns/{quote(name, safe='')}", deadline=deadline), name), reasons)}
    if reasons:
        raise Unanswered(reasons[0])
    return [[records[name] for name in names if not records[name].get("withdrawn")]
            for names in found]


# --- uv -----------------------------------------------------------------------------------------

_PIN = re.compile(r"^([\w.-]+)==([^\s;]+)", re.MULTILINE | re.ASCII)


def _uv_newest(folder: str, python: str | None, cutoff: str, wanted: list[str]) -> dict[str, str]:
    """The newest version uv resolves for each requirement, by name, published before `cutoff`.

    `--no-build` keeps a read from running a package's build; `--no-deps` keeps the packages from
    constraining each other."""
    code, out, err = run(
        ["uv", "pip", "compile", "-", "--no-deps", "--no-build", "--universal", "--no-header",
         "--no-annotate", "--color", "never", "--exclude-newer", cutoff,
         *(["--python-version", python] if python else [])],
        folder, stdin="\n".join(wanted) + "\n", env={"UV_PYTHON_DOWNLOADS": "never"})
    if code != 0:
        raise Unanswered(f"uv: {_said(err)}")
    if "upload date" in err:
        raise Unanswered("the Python registry gives no publish dates, so the wait cannot be kept")
    newest: dict[str, str] = {}
    for name, version in _PIN.findall(out):
        held = newest.get(name)
        if held is None or (version_key(version) or ()) > (version_key(held) or ()):
            newest[name] = version
    return newest


def _uv_versions(folder: str, python: str | None, cutoff: str, wanted: dict[str, str],
                 reasons: list[str]) -> dict[str, str]:
    """`_uv_newest` in one call, or package by package when one of them spoils it."""
    if not wanted:
        return {}
    try:
        newest = _uv_newest(folder, python, cutoff, list(wanted.values()))
    except Unanswered:
        newest = {}
        for part in _each(wanted.values(),
                          lambda line: _uv_newest(folder, python, cutoff, [line]), reasons):
            newest.update(part)
        return newest
    reasons += [f"uv named no version of {name}" for name in wanted if name not in newest]
    return newest


def uv_answer(root: Path, lock: str, cutoff: str) -> Answer:
    answer = Answer()
    data = read_toml(root / lock)
    packages = [item for item in data.get("package") or [] if isinstance(item, dict)]
    if not packages:
        answer.reasons.append(f"{lock} could not be read")
        return answer
    versions: dict[str, list[str]] = {}
    direct: set[str] = set()
    public: list[tuple[str, str]] = []
    elsewhere: set[str] = set()
    for item in packages:
        name, version, source = item.get("name", ""), item.get("version"), item.get("source") or {}
        if "virtual" in source or "editable" in source:
            groups = [item.get("dependencies") or []]
            for key in ("optional-dependencies", "dev-dependencies"):
                groups += (item.get(key) or {}).values()
            direct |= {dep["name"] for group in groups for dep in group}
        elif "registry" not in source or not version or not _PYPI_NAME.fullmatch(name):
            answer.not_compared.append(f"{lock}: {name} (no registry version)")
        else:
            versions.setdefault(name, []).append(version)
            if str(source["registry"]).startswith(PYPI):
                public.append((name, version))
            else:
                elsewhere.add(name)
    _not_asked(answer, lock, elsewhere, "from a registry other than PyPI")

    current = {name: max(versions[name], key=lambda text: version_key(text) or ((), False, 0))
               for name in sorted(direct & set(versions) - elsewhere)}
    python = re.search(r"\d+\.\d+", str(data.get("requires-python") or ""))
    ask = (str((root / lock).parent), python.group() if python else None, cutoff)
    newest = _uv_versions(*ask, {name: name for name in current}, answer.reasons)
    beyond = {}
    for name, version in newest.items():
        now, target = version_key(current.get(name, "")), version_key(version)
        if now and target and target > now and level(now, target) == "major":
            beyond[name] = f"{name}<{(now[0] or (0,))[0] + 1}"
    within = _uv_versions(*ask, beyond, answer.reasons)
    for name, version in current.items():
        try:
            rows = proposals(version, [found[name] for found in (newest, within) if name in found])
        except Unanswered as failed:
            answer.reasons.append(f"{name}: {failed}")
            continue
        answer.updates += [{"name": name, **row, "path": lock} for row in rows]

    try:
        records = osv_records([{"package": {"name": name, "ecosystem": "PyPI"}, "version": version}
                               for name, version in public])
    except Unanswered as failed:
        answer.reasons.append(str(failed))
    else:
        for (name, version), found in zip(public, records):
            answer.vulnerabilities += [{**row, "path": lock}
                                       for row in _osv_rows(name, version, found, "PyPI")]
    return answer


# --- npm ----------------------------------------------------------------------------------------

_COMPARATOR = re.compile(r"(>=|<=|>|<|=)?\s*(v?\d[\w.+-]*)", re.ASCII)
_PARTIAL = re.compile(r"\d+(?:\.\d+)?", re.ASCII)   # npm reads `1.2` as every 1.2.x
_NPM_ENV = {"npm_config_update_notifier": "false", "npm_config_fund": "false"}


def npm_range(version: str, spec: str) -> tuple[bool, str | None]:
    """Whether an advisory's range holds `version`, and the version that ends it. A range this
    does not read, or a bound it cannot order, holds: a warning too many, never one too few."""
    for part in spec.split("||"):
        rules = _COMPARATOR.findall(part)
        if not rules or _COMPARATOR.sub("", part).strip(" ,"):
            return True, None
        fixed, holds = None, True
        for operator, text in rules:
            place, start = order(version, text), text.removeprefix("v")
            if (operator not in ("<", ">") and _PARTIAL.fullmatch(start)
                    and version.startswith(f"{start}.")):
                place = 0
            holds = holds and (place is None or {">=": place >= 0, "<=": place <= 0, ">": place > 0,
                                                 "<": place < 0}.get(operator, place == 0))
            if operator == "<":
                fixed = text
        if holds:
            return True, fixed
    return False, None


def _npm_place(url: str) -> str:
    """A registry or a tarball URL without scheme and credentials, ready to compare by prefix."""
    return re.sub(r"^https?://(?:[^/@]*@)?", "", url, flags=re.IGNORECASE).rstrip("/") + "/"


def _npm_registries(folder: str) -> tuple[str, dict[str, str]]:
    """The registry npm asks by default and the one of each scope, as npm itself reads them: the
    person's own file and the environment count too."""
    code, out, err = run(["npm", "config", "list", "--json"], folder, env=_NPM_ENV)
    said = _json(out, "npm config") if code == 0 else None
    if not isinstance(said, dict) or not isinstance(said.get("registry"), str):
        raise Unanswered(f"npm does not tell its registry, so nothing was asked: {_said(err)}")
    return _npm_place(said["registry"]), {
        key.removesuffix(":registry").lower(): _npm_place(str(value))
        for key, value in said.items() if key.startswith("@") and key.endswith(":registry")}


def _npm_source(packages: dict[str, Any], place: str) -> str:
    """Where the lock says a package came from; a bundled one came inside the package above it."""
    item = packages.get(place) or {}
    while item.get("inBundle") and not item.get("resolved") and "/node_modules/" in place:
        place = place.rpartition("/node_modules/")[0]
        item = packages.get(place) or {}
    return str(item.get("resolved") or "")


def _audit_lock(locked: dict[str, set[str]]) -> dict:
    """A lock with these names and versions and nothing else; a second version of a name nests."""
    places: dict[str, dict] = {"": {}}
    for name, versions in locked.items():
        for depth, version in enumerate(sorted(versions)):
            holder = f"node_modules/cq-nested-{depth}/" if depth else ""
            if depth:
                places.setdefault(holder.rstrip("/"), {})
            places[f"{holder}node_modules/{name}"] = {"version": version}
    return {"lockfileVersion": 3, "requires": True, "packages": places}


def _npm_audit(folder: str, locked: dict[str, set[str]]) -> list[dict]:
    _code, out, err = run(["npm", "audit", "--package-lock-only", "--json"], folder, env=_NPM_ENV)
    report = _json(out, "npm audit") if out.strip() else {}
    if not isinstance(report, dict) or not isinstance(report.get("vulnerabilities"), dict):
        said = report.get("message") if isinstance(report, dict) else None
        raise Unanswered(f"npm audit: {_said(str(said or err))}")
    rows: dict[tuple[str, str, str], dict] = {}
    for name, item in report["vulnerabilities"].items():
        for advisory in item.get("via") or []:
            if not isinstance(advisory, dict):   # reached through another package's own row
                continue
            url = str(advisory.get("url") or "")
            code = url.rpartition("/")[2] or str(advisory.get("source"))
            for version in sorted(locked.get(name, ())):
                holds, fixed = npm_range(version, str(advisory.get("range") or ""))
                if holds:
                    rows.setdefault((name, version, code), {
                        "id": code, "name": name, "current": version, "fixedIn": fixed,
                        "severity": _severity(advisory.get("severity")), "aliases": [],
                        "url": url})
    return list(rows.values())


def _npm_updates(folder: str, name: str, versions: set[str], cutoff: str) -> list[dict]:
    code, out, err = run(["npm", "view", name, "versions", "time", "dist-tags", "--json"], folder,
                         env=_NPM_ENV)
    if code != 0:
        raise Unanswered(f"npm view {name}: {_said(err)}")
    said = _json(out, "npm view")
    if not isinstance(said, dict) or not isinstance(said.get("time"), dict):
        raise Unanswered(f"the npm registry gives no publish dates for {name}")
    known = said.get("versions") or []
    latest = version_key(str((said.get("dist-tags") or {}).get("latest") or ""))
    # Past `latest` the maintainers publish what they do not recommend yet.
    offered = [text for text in ([known] if isinstance(known, str) else known)
               if (key := version_key(text)) and (latest is None or key <= latest)]
    aged = [text for text in offered if str(said["time"].get(text, "~")) <= cutoff]
    return [{"name": name, **row} for version in sorted(versions)
            for row in proposals(version, aged)]


@contextlib.contextmanager
def _throwaway_folder():
    """A temporary folder that a SIGTERM removes too: the default action skips every `finally`. Only
    the main thread may set a handler, and one the process already has is left alone."""
    with tempfile.TemporaryDirectory(prefix="cq-outdated-") as folder:
        ours = (threading.current_thread() is threading.main_thread()
                and signal.getsignal(signal.SIGTERM) == signal.SIG_DFL)

        def remove(number, _frame):
            shutil.rmtree(folder, ignore_errors=True)
            signal.signal(number, signal.SIG_DFL)
            signal.raise_signal(number)
        if ours:
            signal.signal(signal.SIGTERM, remove)
        try:
            yield folder
        finally:
            if ours:
                signal.signal(signal.SIGTERM, signal.SIG_DFL)


def _lend_settings(settings: Path, folder: str) -> None:
    """Let npm read the target's `.npmrc` from `folder`: in place, through a link, so that no copy of
    its token exists. Where a link cannot be made, a copy nobody else could read at any moment."""
    lent = Path(folder, ".npmrc")
    try:
        lent.symlink_to(settings.resolve())
    except OSError:
        with open(os.open(lent, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as copy:
            copy.write(settings.read_bytes())
        shutil.copymode(settings, lent)


def npm_answer(root: Path, lock: str, cutoff: str) -> Answer:
    answer = Answer()
    packages = read_json(root / lock).get("packages")
    if not isinstance(packages, dict) or not packages:
        answer.reasons.append(f"{lock} has no `packages`: npm 7 or later writes them")
        return answer
    locked: dict[str, set[str]] = {}
    came: dict[str, set[str]] = {}
    at: dict[str, tuple[str, str]] = {}
    for place, item in packages.items():
        if "node_modules/" not in place or item.get("link"):
            continue
        name = str(item.get("name") or place.rpartition("node_modules/")[2])
        version, resolved = item.get("version"), str(item.get("resolved") or "https://")
        if not version or not resolved.startswith("http") or not _NPM_NAME.fullmatch(name):
            answer.not_compared.append(f"{lock}: {name} (no registry version)")
            continue
        at[place] = (name, str(version))
        locked.setdefault(name, set()).add(str(version))
        came.setdefault(name, set()).add(_npm_source(packages, place))
    direct: dict[str, set[str]] = {}
    for place, item in packages.items():
        if "node_modules/" in place:
            continue
        for group in ("dependencies", "devDependencies", "optionalDependencies"):
            for name in item.get(group) or {}:
                found = (at.get(f"{place}/node_modules/{name}" if place else "")
                         or at.get(f"node_modules/{name}"))
                if found:
                    direct.setdefault(found[0], set()).add(found[1])
    if not locked:
        return answer

    with _throwaway_folder() as folder:
        Path(folder, "package.json").write_text("{}\n", encoding="utf-8")
        settings = (root / lock).parent / ".npmrc"   # the target's registry
        if settings.is_file():
            _lend_settings(settings, folder)
        try:
            default, scopes = _npm_registries(folder)
        except Unanswered as failed:
            answer.reasons.append(str(failed))
            return answer
        # npm rewrites its public host to the default registry, so that host ties nothing.
        elsewhere = {name for name, urls in came.items()
                     if scopes.get(name.partition("/")[0].lower(), default) != default
                     or any(url and not _npm_place(url).startswith((default, NPMJS)) for url in urls)}
        unplaced = {name for name, urls in came.items() if not any(urls)} - elsewhere
        _not_asked(answer, lock, elsewhere, f"tied to a registry other than {default.rstrip('/')}")
        _not_asked(answer, lock, unplaced, "the lock omits `resolved` "
                   "(npm's `omit-lockfile-registry-resolved`)")
        locked = {name: held for name, held in locked.items() if name not in elsewhere | unplaced}
        if not locked:
            return answer
        Path(folder, "package-lock.json").write_text(json.dumps(_audit_lock(locked)),
                                                     encoding="utf-8")
        try:
            answer.vulnerabilities += _npm_audit(folder, locked)
        except Unanswered as failed:
            answer.reasons.append(str(failed))
        for rows in _each(sorted(direct.keys() & locked.keys()),
                          lambda name: _npm_updates(folder, name, direct[name], cutoff),
                          answer.reasons):
            answer.updates += rows
    for row in (*answer.updates, *answer.vulnerabilities):
        row["path"] = lock
    return answer


# --- GitHub Actions -----------------------------------------------------------------------------

def _action_tags(slug: str, cwd: str) -> dict[str, str]:
    """Each version tag and the commit it names."""
    code, out, err = run(["git", "ls-remote", "--tags", f"https://github.com/{slug}"], cwd,
                         env={"GIT_TERMINAL_PROMPT": "0"})
    if code != 0:
        raise Unanswered(f"{slug}: {_said(err)}")
    tags: dict[str, str] = {}
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        name = ref.removeprefix("refs/tags/")
        peeled = name.endswith("^{}")   # an annotated tag's commit, listed after the tag itself
        name = name.removesuffix("^{}")
        if _VERSION_TAG.fullmatch(name) and (peeled or name not in tags):
            tags[name] = sha
    return tags


def _long_major(tag: str) -> bool:
    """What tells a date or a build number from a version: a major of four digits or more. The `v`
    does not, since an action may drop or adopt it, nor the number of parts: `v5` moves over `v5.0.0`."""
    return len(tag.removeprefix("v").partition(".")[0]) > 3


def _pinned_version(slug: str, sha: str, tags: dict[str, str]) -> str:
    """The most specific version tag on the commit: `v4.2.1` rather than the moving `v4`, and either
    rather than a date or a build number, which no advisory is written about."""
    named = [name for name, commit in tags.items() if commit == sha]
    if not named:
        raise Unanswered(f"{slug}@{sha[:12]} carries no version tag")
    return max(named, key=lambda name: (not _long_major(name), name.count("."), version_key(name)))


def _action_releases(slug: str, cwd: str) -> list[dict]:
    code, out, err = run(["gh", "api", "--hostname", "github.com",
                          f"repos/{slug}/releases?per_page=100"], cwd)
    if code != 0:
        raise Unanswered(f"{slug} releases: {_said(err)}")
    said = _json(out, "GitHub")
    found = [item for item in said if isinstance(item, dict)] if isinstance(said, list) else []
    if not all(isinstance(item.get("tag_name"), str) for item in found):
        raise Unanswered(f"{slug} releases: GitHub answered one without its tag name")
    return found


def _public_name(slug: str, cwd: str) -> str:
    """The action's own spelling of its name, only when GitHub says its repository is public."""
    code, out, err = run(["gh", "api", "--hostname", "github.com", f"repos/{slug}"], cwd)
    said = _json(out, "GitHub") if code == 0 else {}
    if not isinstance(said, dict) or said.get("private") is not False or not said.get("full_name"):
        why = ("its repository is private" if isinstance(said, dict) and said.get("private")
               else f"GitHub does not say its repository is public: {_said(err)}")
        raise Unanswered(f"{slug} not asked about in OSV, {why}")
    return str(said["full_name"])


def _action(slug: str, shas: set[str], cwd: str,
            cutoff: str) -> tuple[str | None, list[str], Answer]:
    """The name OSV may be asked about, the pinned versions and the updates."""
    answer = Answer()
    tags = _action_tags(slug, cwd)
    pinned = {}
    for sha in sorted(shas):
        try:
            pinned[sha] = _pinned_version(slug, sha, tags)
        except Unanswered as failed:
            answer.reasons.append(str(failed))
    name = None
    try:
        name = _public_name(slug, cwd)
    except Unanswered as failed:
        answer.reasons.append(str(failed))
        answer.not_compared.append(str(failed))
    try:
        releases = _action_releases(slug, cwd)
    except Unanswered as failed:
        answer.reasons.append(str(failed))
        return name, list(pinned.values()), answer
    # A moving tag (`v1`, `v1.2`) has the date of the release on its commit.
    dated = {tags.get(item.get("tag_name")) for item in releases if item.get("published_at")}
    aged = [item["tag_name"] for item in releases
            if item.get("tag_name") in tags and not item.get("draft") and not item.get("prerelease")
            and str(item.get("published_at") or "~") <= cutoff]
    shapes = {_long_major(tag) for tag in (*pinned.values(), *(
        item["tag_name"] for item in releases if item.get("published_at") and item["tag_name"] in tags))}
    for sha, version in pinned.items():
        now = version_key(version)
        undated = sorted((tag for tag, commit in tags.items()
                          if commit not in dated and version_key(tag) > now
                          and _long_major(tag) in shapes), key=version_key)
        if undated:
            answer.reasons.append(f"{slug} has {len(undated)} tag(s) after {version} with no dated "
                                  f"release: {', '.join(undated[-5:])}")
        answer.updates += [{"name": slug, **row, "currentSha": sha, "targetSha": tags[row["target"]]}
                           for row in proposals(version, aged)]
    return name, list(pinned.values()), answer


def actions_answer(root: Path, workflows: list[str], cutoff: str) -> Answer:
    answer = Answer()
    pins: dict[str, set[str]] = {}
    for path in workflows:
        for slug, ref in action_uses(root, path):
            if is_sha(ref):
                pins.setdefault(slug, set()).add(ref)
    found = _each(sorted(pins), lambda slug: _action(slug, pins[slug], str(root), cutoff),
                  answer.reasons)
    for _name, _versions, part in found:
        answer.add(part)
    asked = [(name, versions) for name, versions, _part in found if name]
    try:
        # Asked by name alone: OSV matches no version of an action, so the ranges are read here.
        records = osv_records([{"package": {"name": name, "ecosystem": "GitHub Actions"}}
                               for name, _versions in asked])
    except Unanswered as failed:
        answer.reasons.append(str(failed))
        return answer
    for (name, versions), known in zip(asked, records):
        for version in versions:
            reached = [item for item in known if _reach(item, "GitHub Actions", name, version)[0]]
            answer.vulnerabilities += _osv_rows(name, version, reached, "GitHub Actions")
    return answer
