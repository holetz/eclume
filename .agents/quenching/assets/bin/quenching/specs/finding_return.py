"""The return of a finding about quenching to quenching's own store, which is public.

**What leaves.** Seven closed values and never a sentence somebody wrote: `values_of` takes them out
of the finding, and `build` makes the new file from them alone, checking each again, because the
finding may come from a hand edit or from another version of `cq`. `cleared` is the leak gate of the
repository the finding was seen in. A value that fails leaves the finding where it is (`Stays`).

**How it leaves.** `plan_of` says what would, with the digest the write asks for. `give` copies it
through a temporary repository (`away`), under a fixed author and with none of the person's git
configuration, and then marks each one `returned` where it was seen. What keeps all of them in place
is `Kept`, or the store's own refusal."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import subprocess
import tempfile
from datetime import date, datetime, timezone

from quenching.common import identity
from quenching.common.git import run_network, unattended
from quenching.common.home import REPOSITORY
from quenching.common.leak import guard_text
from quenching.common.remote import github_slug
from quenching.specs import activity, elements
from quenching.specs.backends.base import BackendRefusal
from quenching.specs.backends.git import DEFAULT_REMOTE, NO_FETCH_ENV, GitBackend
from quenching.specs.findings import (_CODE, _STEP, ABOUT_FLOWS, DEFECTS, PERSON, RETURN_STAGE,
                                      SEVERITIES, from_of, readable, refuse, sift)

STAGE = RETURN_STAGE
FROM = ("open", "waiting")       # the states a finding may be returned from
URL = f"https://github.com/{REPOSITORY}.git"
AUTHOR = ("quenching", identity.LEASE_EMAIL)
ASK_TIMEOUT_S = 10
GIT_NEEDED = (2, 32)        # the first with `GIT_CONFIG_GLOBAL`
ANSWER = "The person agreed to return it to quenching"
_ID = re.compile(r"([0-9]{4})([0-9]{2})([0-9]{2})-[0-9a-f]{8}")
_VERSION = re.compile(r"[0-9]{1,3}(?:\.[0-9]{1,3}){2}")
_SAID = {
    "wrong-refusal": "quenching refuses what it should accept",
    "missing-refusal": "quenching accepts what it should refuse",
    "crash": "quenching stops with an error of its own",
    "wrong-result": "quenching gives a wrong result",
    "contradictory-text": "two instructions of quenching contradict each other",
    "missing-instruction": "quenching lacks an instruction",
    "needless-cost": "quenching spends more than the work needs",
    "other": "quenching does something else that it should not",
}


class Stays(Exception):
    """The finding is not returned: the `field` that failed and why, never its value."""

    def __init__(self, field: str, why: str) -> None:
        super().__init__(f"`{field}` {why}")
        self.field = field


def values_of(finding: dict) -> dict:
    """The seven values of a finding that may leave, unchecked."""
    about = finding["about"]
    return {"id": finding["id"], "severity": finding["severity"],
            **{key: about.get(key) for key in ("flow", "step", "code", "defect", "version")}}


def says_nothing(values: dict) -> bool:
    """Whether the values alone would tell quenching nothing to act on."""
    return values["defect"] == "other" or not (values["code"] or values["step"])


def _dated(ident: str) -> bool:
    found = _ID.fullmatch(ident)
    try:
        return found is not None and bool(date(*map(int, found.groups())))
    except ValueError:                          # a day no calendar has
        return False


def _check(values: dict, known_code) -> None:
    def flow(value: str) -> bool:
        pillar, _, name = value.partition("/")
        return name in ABOUT_FLOWS.get(pillar, ())

    rules = {"id": (_dated, "is not a day and 8 hex digits"),
             "severity": (SEVERITIES.__contains__, "is no severity"),
             "flow": (flow, "is no flow of this version of quenching"),
             "step": (_STEP.fullmatch, "is not the number of a step"),
             "code": (_CODE.fullmatch, "is no refusal code"),
             "defect": (DEFECTS.__contains__, "is no kind of defect"),
             "version": (_VERSION.fullmatch, "is not `X.Y.Z`")}
    for field, (fits, why) in rules.items():
        value = values[field]
        if value is None and field in ("step", "code"):
            continue
        if not (isinstance(value, str) and fits(value)):
            raise Stays(field, why)
    if values["code"] is not None and not known_code(values["code"]):
        raise Stays("code", "is no refusal code of this version of quenching: the defect may be gone")


def build(values: dict, moment: datetime, known_code) -> dict:
    """The finding quenching gets, from `values_of` alone, or `Stays`. `moment` is when it is
    returned, of which only the UTC day leaves; `known_code(code)` tells whether the payload has
    that refusal code."""
    _check(values, known_code)
    flow, step, code = values["flow"], values["step"], values["code"]
    at = f"{moment.astimezone(timezone.utc):%Y-%m-%d}T00:00:00Z"
    place = flow + (f" at step {step}" if step else "")
    return {
        "id": values["id"],
        "title": f"{values['defect']} in {place}" + (f" with {code}" if code else ""),
        "severity": values["severity"],
        "effect": f"{_SAID[values['defect']]}, for whoever runs {flow} in version "
                  f"{values['version']}",
        "recommendation": "Reproduce it from these values and correct it; the text of the finding "
                          "stayed in the store where it was seen, under the same id",
        "source": {"stage": STAGE, "spec": None, "commit": None, "key": None},
        "about": {"flow": flow, **({"step": step} if step else {}),
                  **({"code": code} if code else {}), "defect": values["defect"],
                  "version": values["version"]},
        "status": {"state": "open", "at": at, "by": None, "agent": False},
        "history": [],
    }


def cleared(item: dict, root: str) -> str:
    """The file of a built finding, once the leak gate of the repository at `root` gave it back
    unchanged; `Stays` otherwise. A denylist that cannot be applied raises `DenylistRefused`, which
    keeps every finding in place and not this one alone."""
    text = elements.render(item)
    clean, found = guard_text(text, root)
    if found or clean != text:
        raise Stays("text", "matches the leak gate of this repository"
                    + (f" ([{found[0].label}])" if found else ""))
    return text


# -- the plan ------------------------------------------------------------------- #
class Kept(Exception):
    """Every finding stays where it is, and why."""


def _left(finding: dict, unsent: set[str]) -> str | None:
    """Why a finding about quenching is not one to return, before its values are read."""
    state = finding["status"]["state"]
    if finding["source"]["stage"] == STAGE:
        return "it came here by return"
    if finding.get("returned"):
        return f"it was already returned on {finding['returned']}, and is returned once"
    if finding["id"] in unsent:
        return "it was not sent yet: `cq specs push`"
    if state not in FROM:
        return f"it is in `{from_of(finding)}`"
    if says_nothing(values_of(finding)):
        return "its closed values say nothing to act on: a defect of `other`, or no code and no step"
    return None


def plan_of(origin: GitBackend, root: str, moment: datetime, known_code) -> dict:
    """`{leaves, left, digest}` of the open findings about quenching in the store `origin`: each one
    that would leave with its `from`, its values and the exact `text` of its file, and each other
    with why it stays. `digest` is None when none leaves."""
    about = [f for f in sift(origin.list_findings())["open"] if f.get("about")]
    leaves, left = [], []
    unsent = {name.rpartition("/")[2].removesuffix(".json")
              for name in (origin.pending_state() or {}).get("artifacts", ())} if about else set()
    for finding in sorted(about, key=lambda f: f["id"]):
        why = _left(finding, unsent)
        if why is None:
            try:
                values = values_of(finding)
                item = build(values, moment, known_code)
                leaves.append({"id": finding["id"], "from": from_of(finding), "values": values,
                               "question": finding["status"].get("question"),
                               "item": item, "text": cleared(item, root)})
            except Stays as stays:
                why = str(stays)
        if why:
            left.append({"id": finding["id"], "why": why})
    return {"leaves": leaves, "left": left, "digest": digest_of(leaves) if leaves else None}


def digest_of(leaves: list[dict]) -> str:
    """What the plan holds, to the byte: the address, and each `from` and file in order of id."""
    said = json.dumps([REPOSITORY, [[one["from"], one["text"]] for one in leaves]])
    return hashlib.sha256(said.encode()).hexdigest()


def is_home(url: str | None) -> bool:
    return github_slug(url or "").casefold() == REPOSITORY.casefold()


# -- the way there ---------------------------------------------------------------- #
def ask_permission() -> None:
    """Whether the account of `gh` may push to quenching; `Kept` for every answer but `true`."""
    argv = ["gh", "api", "--hostname", "github.com", f"repos/{REPOSITORY}", "--jq",
            ".permissions.push"]
    try:
        run = run_network(argv, timeout=ASK_TIMEOUT_S, input=b"",
                          env={**os.environ, "GH_PROMPT_DISABLED": "1"})
    except subprocess.TimeoutExpired:
        raise Kept(f"`gh` gave no answer in {ASK_TIMEOUT_S} s") from None
    except OSError:
        raise Kept("`gh` is not installed, so nothing says who may push to quenching") from None
    if run.returncode != 0:
        raise Kept(f"`gh` could not say whether this account may push to {REPOSITORY} (exit "
                   f"{run.returncode}): `gh auth status`")
    if run.stdout.strip() != b"true":
        raise Kept(f"the account of `gh` may not push to {REPOSITORY}")


def _run(cwd: str, env: dict, *argv: str) -> str:
    """Stdout of a git command that reaches no remote; `Kept` when it fails."""
    try:
        run = subprocess.run(["git", *argv], cwd=cwd, env=env, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Kept(f"git could not prepare the copy ({type(exc).__name__})") from None
    if run.returncode != 0:
        raise Kept(f"git could not prepare the copy: git {argv[0]} exited {run.returncode}")
    return run.stdout.decode("utf-8", "replace")


def _network_settings(base: str) -> dict[str, str]:
    """The proxy and the certificates of the person's own git configuration, which the copy keeps."""
    env = {**_without_git(os.environ), **{k: v for k, v in os.environ.items()
                                          if k in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM",
                                                   "GIT_CONFIG_SYSTEM")},
           "GIT_CEILING_DIRECTORIES": os.path.dirname(base)}
    kept = {"http.proxy": "http.proxy", "http.sslcainfo": "http.sslCAInfo",
            "http.sslcapath": "http.sslCAPath", "http.sslbackend": "http.sslBackend"}
    try:
        run = subprocess.run(["git", "config", "-z", "--get-urlmatch", "http", URL], cwd=base,
                             env=env, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return {}
    out = {}
    for row in run.stdout.decode("utf-8", "replace").split("\0"):
        key, _, value = row.partition("\n")
        if key.lower() in kept and value:
            path = key.lower().startswith("http.sslca")
            out[kept[key.lower()]] = os.path.expanduser(value) if path else value
    return out


def _without_git(env) -> dict[str, str]:
    """`env` without what a caller says to git: whose commit, which repository, what to trace. What
    git needs to run and to trust the host stays."""
    return {k: v for k, v in env.items() if not k.upper().startswith("GIT_")
            or k.upper() in ("GIT_EXEC_PATH", "GIT_SSL_CAINFO", "GIT_SSL_CAPATH")}


def _isolated(base: str, day: str) -> dict[str, str]:
    """The environment of the copy: an empty home, no git configuration but the network settings,
    and the fixed author at midnight UTC. `gh` alone gets the person's home back."""
    home = os.path.join(base, "home")
    env = {k: v for k, v in _without_git(os.environ).items() if k != NO_FETCH_ENV}
    env.update({"HOME": home, "XDG_CACHE_HOME": os.path.join(home, "cache"),
                "QUENCHING_RETURN_HOME": os.environ.get("HOME", ""),
                "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.path.join(base, "gitconfig")})
    for who in ("AUTHOR", "COMMITTER"):
        env.update({f"GIT_{who}_NAME": AUTHOR[0], f"GIT_{who}_EMAIL": AUTHOR[1],
                    f"GIT_{who}_DATE": f"{day}T00:00:00+0000"})
    return env


@contextlib.contextmanager
def _environment(env: dict[str, str]):
    """`env` as the whole environment of this process, which `GitBackend` hands to git."""
    held = dict(os.environ)
    try:
        os.environ.clear()
        os.environ.update(env)
        yield
    finally:
        os.environ.clear()
        os.environ.update(held)


def _judge_author(repo: str) -> None:
    """`Kept` when the person's own allowlist does not admit the fixed author: it is their rule, and
    the empty home of the copy would hide it."""
    try:
        allow = identity.load_allowlist(repo)
    except identity.AllowlistInvalid as invalid:
        raise Kept(f"your own configuration cannot be read: {invalid}") from None
    if allow and not identity.allowed(AUTHOR[1], allow):
        raise Kept(f"sp-identity-not-allowed: {AUTHOR[1]}, the author of every return, is outside "
                   f"the {identity.KEY} of your own configuration")


@contextlib.contextmanager
def away(day: str):
    """`(repository, environment)` of the copy: a temporary repository outside every other one,
    whose `origin` is quenching. Removed at the end, on failure too."""
    with tempfile.TemporaryDirectory(prefix="quenching-return-", ignore_cleanup_errors=True) as base:
        found = re.search(r"(\d+)\.(\d+)", _run(base, _without_git(os.environ), "version"))
        if not found or tuple(map(int, found.groups())) < GIT_NEEDED:
            raise Kept("the copy needs git {}.{} or newer".format(*GIT_NEEDED))
        repo, env = os.path.join(base, "repo"), _isolated(base, day)
        os.mkdir(env["HOME"])
        settings = _network_settings(base)
        open(env["GIT_CONFIG_GLOBAL"], "w", encoding="utf-8").close()
        for key, value in settings.items():
            _run(base, env, "config", "--file", env["GIT_CONFIG_GLOBAL"], key, value)
        _run(base, env, "init", "--quiet", "--template=", "--object-format=sha1", repo)
        for argv in (("i18n.commitEncoding", "UTF-8"), ("gc.auto", "0"),
                     ("maintenance.auto", "false"), ("remote.origin.url", URL),
                     ("credential.helper", ""),
                     ("--add", "credential.helper",
                      '!HOME="$QUENCHING_RETURN_HOME" gh auth git-credential')):
            _run(repo, env, "config", *argv)
        _judge_author(repo)
        for argv in (("ls-remote", "--get-url", DEFAULT_REMOTE),
                     ("remote", "get-url", "--all", DEFAULT_REMOTE),
                     ("remote", "get-url", "--push", "--all", DEFAULT_REMOTE)):
            if _run(repo, env, *argv).splitlines() != [URL]:
                raise Kept("git would reach another address than quenching's, so nothing says who "
                           "may push there")
        yield repo, env


# -- the write ---------------------------------------------------------------------- #
def _stage(finding: dict | None) -> str | None:
    source = (finding or {}).get("source")
    stage = source.get("stage") if isinstance(source, dict) else None
    return stage if isinstance(stage, str) else None


def mark(finding: dict | None, closed: bool, frm: str, ident: str, *, at: str, by: str | None,
         agent: bool) -> tuple[dict, bool] | None:
    """`(finding, closed)` of one that quenching now has, None when it is already marked, or
    `sp-finding-moved` when it is no longer where the plan read it."""
    if finding is None or not readable(finding, closed):
        raise refuse("sp-finding-moved", f"finding `{ident}` can no longer be read here")
    if finding["status"]["state"] == "returned":
        return None
    now = from_of(finding)
    if now != frm or finding.get("returned") or now.partition("@")[0] not in FROM:
        raise refuse("sp-finding-moved", f"finding `{ident}` is at `{now}` by now, and keeps it",
                     **{"from": now})
    status = {"state": "returned", "at": at, "by": by, "agent": agent, "via": PERSON,
              **({"answer": ANSWER} if finding["status"]["state"] == "waiting" else {})}
    out, _ = elements.revise(finding, {"status": status, "returned": at[:10]}, at=at, actor=by,
                             agent=agent)
    return out, True


def give(origin: GitBackend, leaves: list[dict], moment: datetime, *, by: str | None,
         agent: bool) -> dict:
    """Send the unsent queue of `origin`, copy `leaves` to quenching in one commit and mark each
    one: `{home, results}`, a result being `{id, copied, marked, why?}`. `Kept`, or the refusal of
    a store, when nothing says that a copy landed; `home` when quenching's store is this one."""
    at = activity.stamp(moment)
    with away(at[:10]) as (repo, env):
        try:
            origin.push(collapse=False)
        except BackendRefusal as refused:
            raise Kept("the unsent writes of this store go before the copy, and they did not: "
                       f"{refused.err['code']}: {refused.err['message']}") from None
        with _environment(env), unattended():
            there = GitBackend(repo, card=None).add_findings(
                {one["id"]: one["item"] for one in leaves},
                lambda found: _stage(found) in (None, STAGE))
    if any(_stage(found) not in (None, STAGE) for found in there.values()):
        return {"home": True, "results": []}
    results = []
    for one in leaves:
        ident = one["id"]
        result = {"id": ident, "copied": ident not in there, "marked": False}
        results.append(result)
        if ident in there and _stage(there[ident]) != STAGE:
            result["why"] = "quenching holds a file under this id that nobody can read"
            continue
        try:
            origin.update_finding(ident, lambda finding, closed, *_: mark(
                finding, closed, one["from"], ident, at=at, by=by, agent=agent))
            result["marked"] = True
        except BackendRefusal as refused:
            result["why"] = f"{refused.err['code']}: {refused.err['message']}"
    return {"home": False, "results": results}
