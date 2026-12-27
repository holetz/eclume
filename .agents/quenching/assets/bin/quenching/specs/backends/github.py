"""The `gh` transport: one call and its refusals, the repository cache, and which repository the
checkout points at. The card (`specs/cards.py`) and the reader of the old store
(`specs/legacy/github.py`) use it; no spec is kept in an issue."""
from __future__ import annotations

import hashlib
import json
import os
import re
import time

from quenching.common.cache import cache_path
from quenching.common.git import _git, time_left, tool_timeout_s
from quenching.common.remote import github_slug, is_github, normalize_remote, remote_host
from quenching.common.io import read_text, write_text
from quenching.common.leak import shown_error
from quenching.specs.backends.base import (parse_retry_after,
                                           refuse_write)
from quenching.specs import store


# `gh`'s own exit code for "no host is authenticated", distinct from the 1 it uses for an
# API that answered with an error. Telling the two apart is the whole point of shelling out
# to `gh` instead of speaking HTTP: one is fixed by `gh auth login`, the other is not.
GH_NOT_AUTHENTICATED = 4
# OURS, never one of gh's: the binary is not on PATH, so no process ever started.
GH_MISSING = 127
GH_TIMEOUT = 124
GH_MAX_ATTEMPTS = 3
GH_RETRY_BACKOFF = (0.25, 0.5)
GH_CACHE_VERSION = 1
GH_CACHE_TTL_S = 300


normalize_github_remote = normalize_remote


def github_cache_path(remote: str) -> str:
    """Return the per-user cache path for one normalized GitHub remote."""
    normalized = normalize_github_remote(remote)
    key = hashlib.sha256(normalized.encode()).hexdigest()[:32]
    return cache_path("github", f"{key}.json")


def github_cache_read(remote: str) -> dict:
    """Read a fresh resolution cache entry, treating every malformed entry as a miss."""
    normalized = normalize_github_remote(remote)
    if not normalized:
        return {}
    try:
        value = json.loads(read_text(github_cache_path(normalized)) or "null")
    except (TypeError, ValueError):
        return {}
    if not isinstance(value, dict) or value.get("version") != GH_CACHE_VERSION \
            or value.get("remote") != normalized:
        return {}
    created = value.get("createdAt")
    if not isinstance(created, (int, float)) or time.time() - created > GH_CACHE_TTL_S:
        return {}
    if not isinstance(value.get("repo"), str) or not value["repo"].strip():
        return {}
    return value


def github_cache_write(remote: str, repo: str, open_issues: int | None) -> None:
    """Remember a resolution without making the cache authoritative or part of the repository."""
    normalized = normalize_github_remote(remote)
    if not normalized:
        return
    payload = {"version": GH_CACHE_VERSION, "remote": normalized, "repo": repo,
               "openIssues": open_issues, "createdAt": time.time()}
    path = github_cache_path(normalized)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_text(path, json.dumps(payload))
    except OSError:
        pass


def _gh_transient(code: int, stdout: str, stderr: str) -> bool:
    """Whether a failed `gh` call may succeed if the same request is tried again."""
    if code == GH_TIMEOUT:
        return True
    text = f"{stdout}\n{stderr}".lower()
    return "rate limit" in text or bool(re.search(r"http\s+(?:429|500|502|503|504)\b", text))


_GH_WRITE_FLAGS = ("-f", "-F", "--field", "--raw-field", "--input")


def _gh_is_read(argv: tuple[str, ...]) -> bool:
    """Whether a `gh` call only reads, and is therefore safe to repeat.

    `gh api` is a GET unless `-X`/`--method` says otherwise OR a body/field flag is present
    (gh then defaults to POST). Of the porcelain verbs only `list` and `view` read; anything
    unrecognised counts as a write, because the guard that uses this must fail closed."""
    if not argv:
        return False
    if argv[0] == "api":
        method = "GET"
        for i, token in enumerate(argv):
            if token in ("-X", "--method") and i + 1 < len(argv):
                method = argv[i + 1].upper()
            elif token.startswith("--method="):
                method = token.split("=", 1)[1].upper()
            elif token in _GH_WRITE_FLAGS and method == "GET":
                method = "POST"
        return method == "GET"
    return len(argv) > 1 and argv[1] in ("list", "view")


def _gh_is_idempotent(argv: tuple[str, ...]) -> bool:
    """Whether repeating a `gh` call leaves GitHub in the same state as running it once.

    Reads, plus the whole-value writes this backend makes: `gh api -X PATCH|PUT|DELETE` and
    `gh issue edit`. A POST is never here: a timeout can fire after GitHub accepted it, and a
    second attempt would create a second issue or comment."""
    if _gh_is_read(argv):
        return True
    if argv[:1] == ("api",):
        for i, token in enumerate(argv):
            if token in ("-X", "--method") and i + 1 < len(argv):
                return argv[i + 1].upper() in ("PATCH", "PUT", "DELETE")
            if token.startswith("--method="):
                return token.split("=", 1)[1].upper() in ("PATCH", "PUT", "DELETE")
        return False
    return argv[:2] == ("issue", "edit")


def _gh_result(result) -> tuple[int, str, str, int]:
    """Normalize the historical three-field test doubles and the four-field transport result."""
    if len(result) == 4:
        code, stdout, stderr, attempts = result
        return code, stdout, stderr, attempts
    code, stdout, stderr = result
    return code, stdout, stderr, 1


def _gh_run(cwd: str, *argv: str, stdin: str | None = None) -> tuple[int, str, str, int]:
    """Exit code, stdout AND stderr of one `gh` command.

    A SIBLING of `_git_run`, deliberately not a reuse of it. The two binaries fail
    differently and the difference IS the contract here: `gh` answers "nobody is logged in"
    with its own exit 4 and a body-less stderr, and "GitHub said no" with exit 1 plus an
    `HTTP <code>` line, while the JSON explaining why goes to STDOUT. A runner that
    flattened those to "nonzero" could not tell a human to run `gh auth login` rather than
    to check the repository name.

    A missing binary comes back as `GH_MISSING` rather than as an exception, so the one
    failure a user is most likely to hit is an ordinary return value on the path every
    caller already handles — never a traceback out of a `subprocess` call.

    A cwd that does not exist is an error and NOT a fallback to `"."`, for the same reason
    `_git_run` refuses it: `gh repo view` reads the git remote of wherever it runs, so the
    fallback would resolve some other repository and then write specs into it.

    60s and not git's 30: this is a round trip to api.github.com, not a local object
    lookup, and a paginated listing of a busy repository legitimately takes seconds."""
    import subprocess
    reads = _gh_is_read(argv)
    if not reads:
        refuse_write("gh", argv)
    if not os.path.isdir(cwd):
        return 1, "", f"not a directory: {cwd}"
    # ONLY IDEMPOTENT CALLS ARE REPEATED: reads and whole-value PATCH/PUT/DELETE. A timeout can
    # fire after GitHub accepted a POST, and a second attempt would then create a second issue
    # or comment; a failed POST is reported once and the caller decides what is safe to do next.
    max_attempts = GH_MAX_ATTEMPTS if _gh_is_idempotent(argv) else 1
    env = store.subprocess_env("github")
    for attempt in range(1, max_attempts + 1):
        try:
            out = subprocess.run(["gh", *argv], capture_output=True, text=True, encoding="utf-8", errors="replace",
                                 timeout=tool_timeout_s(),
                                 cwd=cwd, input=stdin, env=env)
            code, stdout, stderr = out.returncode, out.stdout, out.stderr
        except FileNotFoundError as e:
            return GH_MISSING, "", str(e), attempt
        except subprocess.TimeoutExpired as e:
            detail = e.stderr or str(e) or "gh command timed out"
            if isinstance(detail, bytes):
                detail = detail.decode(errors="replace")
            code, stdout, stderr = GH_TIMEOUT, "", str(detail)
        except (OSError, ValueError, subprocess.SubprocessError) as e:   # noqa: BLE001
            return 1, "", str(e), attempt
        if code == 0 or attempt == max_attempts or not _gh_transient(code, stdout, stderr):
            return code, stdout, stderr, attempt
        delay = parse_retry_after(stderr, stdout)
        delay = GH_RETRY_BACKOFF[attempt - 1] if delay is None else delay
        if (left := time_left()) is not None and left <= delay:
            return code, stdout, stderr, attempt
        time.sleep(delay)


def _gh_said(stdout: str, stderr: str) -> str:
    """The one line worth quoting back from a failed `gh` call.

    `gh api` SPLITS A FAILURE ACROSS BOTH STREAMS: stderr carries its own one-liner
    (`gh: Not Found (HTTP 404)`) and stdout carries GitHub's JSON body, whose `message` is
    the half that says why — "API rate limit exceeded for user ID 1" against a bare
    "HTTP 403". Quoting only stderr loses the reason; quoting only stdout loses the status
    code, and loses everything for the failures that never reach the API at all."""
    head = next((ln.strip() for ln in (stderr or "").splitlines() if ln.strip()), "")
    # gh prefixes its own one-liners with `gh: `, and every refusal built from this already
    # says "gh said" — kept, the message reads "gh said: gh: Not Found".
    head = head[4:].strip() if head.startswith("gh: ") else head
    detail = ""
    try:
        obj = json.loads(stdout or "")
        if isinstance(obj, dict) and isinstance(obj.get("message"), str):
            detail = obj["message"].strip()
    except (json.JSONDecodeError, TypeError, ValueError):
        detail = ""
    if detail and detail.lower() not in head.lower():
        head = f"{head} — {detail}" if head else detail
    return shown_error(head) or "gh failed without saying why"


def gh_refusal(action: str, code: int, stdout: str, stderr: str, attempts: int = 1) -> dict:
    """Every way a `gh` call can fail, as an exit-2 refusal a human can act on.

    THREE OUTCOMES, THREE DIFFERENT REMEDIES, and separating them is the reason this
    backend is a subprocess and not an HTTP client: the binary is missing (install it),
    the binary is there but nobody is logged in (`gh auth login`), or GitHub itself said
    no (read what it said). Collapsing them into "github failed" would leave the first two
    looking like an outage and send a human hunting a network problem that is not there.

    Authentication is recognised by TWO signals, not one. `gh api` exits 4 when no host is
    configured at all, but a configured host holding a revoked or wrong token gets as far
    as the API and comes back as an ordinary exit 1 with `HTTP 401` — the same shape as a
    404, and the wrong remedy for it.

    Always exit 2, always a refusal and never a finding: nothing was read and nothing was
    written, which is a different statement from "the specs have a problem"."""
    if code == GH_MISSING:
        return {
            "code": "sp-gh-missing", "exit": 2, "action": action,
            "attempts": attempts,
            "message": "backend 'github' needs the `gh` CLI and it is not on PATH — install "
                       "GitHub CLI (https://cli.github.com), then run `gh auth login`; no "
                       "spec was read or written",
        }
    said = _gh_said(stdout, stderr)
    if code == GH_TIMEOUT:
        return {
            "code": "sp-gh-timeout", "exit": 2, "action": action, "attempts": attempts,
            "gh": said,
            "message": f"`gh` timed out while {action} after {attempts} attempt(s) — "
                       f"the GitHub request did not complete; gh said: {said}",
        }
    if code == GH_NOT_AUTHENTICATED or "HTTP 401" in (stderr or "") \
            or "gh auth login" in (stderr or ""):
        return {
            "code": "sp-gh-unauthenticated", "exit": 2, "action": action,
            "attempts": attempts, "gh": said,
            "message": f"`gh` is installed but not authenticated for this repository — run "
                       f"`gh auth login`; gh said: {said}",
        }
    return {
        "code": "sp-gh-api-error", "exit": 2, "action": action, "attempts": attempts,
        "gh": said, "ghExit": code,
        "message": f"github refused {action} — gh said: {said}",
    }


def resolve_github_repo(cwd: str) -> tuple[str, int | None, dict]:
    """`owner/name` for the repository this checkout points at, how many issues it has open,
    and a refusal — the count being `None` wherever it could not be learned for free.

    ASK `gh` FIRST, because it answers the question the API will actually be called with:
    it resolves the remote gh itself would use, honours the `gh repo set-default` a human
    set for a fork, and surfaces the auth failure at RESOLUTION time rather than three
    calls later in the middle of a write.

    The git remote is the fallback and not the primary for exactly that reason — it is a
    string, not an answer: on a fork, `origin` names the fork rather than the repository
    the issues live in. It is kept because a checkout whose gh-to-git integration fails
    (no git on PATH, a checkout gh cannot attribute) still has a legible answer, and
    refusing there would be refusing over a detail of how gh finds the remote.

    THE OPEN-ISSUE COUNT RIDES ALONG ON THIS CALL and costs nothing: `issues` is another
    field of the `--json` this call already makes, so asking for it opens no round trip.
    Measured on holetz/claude-quenching with gh 2.97.0: `issues.totalCount` is 38, the same
    number `gh issue list --state open` reports, and it counts issues only — GitHub's
    `issues` connection excludes pull requests. It is the corroboration that lets a listing
    of zero specs be told apart from a repository that has no issues at all; the `--jq` this
    call used to carry is gone because two fields need the object, not one scalar.

    An `origin` whose host is not GitHub itself (an SSH alias, a GitHub Enterprise) needs one
    proof: `gh repo view` follows it to its real host, while every `gh api` after it goes to the
    default one. So the store and the cards resolve only when `gh` says the repository is on
    github.com, and the cache is skipped there, because an entry does not say it was proven.

    Never guesses a repository it cannot name. A wrong answer here does not fail — it
    silently reads and writes somebody else's issues."""
    declared, refusal = store.declared_store(cwd)
    if refusal:
        return "", None, refusal
    if "github" in declared:
        return declared["github"]["repository"], None, {}
    remote = _git(cwd, "remote", "get-url", "origin").strip()
    shown = shown_error(remote)     # a local origin under the home is shortened too
    normalized_remote = normalize_github_remote(remote)
    unproven = bool(remote) and not is_github(remote)
    cached = {} if unproven else github_cache_read(normalized_remote)
    if cached:
        return cached["repo"], cached.get("openIssues"), {}

    code, out, err, attempts = _gh_result(
        _gh_run(cwd, "repo", "view", "--json", "nameWithOwner,issues" + (",url" if unproven else "")))
    if code == 0 and out.strip():
        try:
            parsed = json.loads(out)
        except json.JSONDecodeError:
            parsed = None
        # gh exited 0 with something other than the object it was asked for. Falling through
        # to the remote is the same degradation this function already applies to every other
        # way gh fails to answer — the repository name is what has to survive.
        view = parsed if isinstance(parsed, dict) else {}
        name = str(view.get("nameWithOwner") or "").strip()
        real_host = remote_host(str(view.get("url") or "")) if unproven else ""
        if name and unproven and real_host != "github.com":
            return "", None, {
                "code": "sp-gh-host-unsupported", "exit": 2, "remote": shown,
                "host": real_host,
                "message": f"specs and cards are kept on github.com, and `gh` says origin "
                           f"({shown}) is on {real_host or 'an unnamed host'}; declare "
                           "`specs.store.github.repository` to keep them in a github.com "
                           "repository. Nothing was sent to GitHub"}
        if name:
            issues = view.get("issues")
            open_issues = issues.get("totalCount") if isinstance(issues, dict) else None
            github_cache_write(normalized_remote, name, open_issues)
            return name, open_issues, {}
    # The two failures the remote cannot repair — no binary, nobody logged in — refuse here
    # with their own remedy instead of degrading into "could not resolve the repository".
    if code in (GH_MISSING, GH_NOT_AUTHENTICATED) or "gh auth login" in (err or ""):
        return "", None, gh_refusal("resolving the repository", code, out, err, attempts)
    url = remote
    name = github_slug(url)
    if name:
        # The remote answers the name and nothing else: no count, and never a guess at one.
        github_cache_write(normalized_remote, name, None)
        return name, None, {}
    return "", None, {
        "code": "sp-gh-repo-unresolved", "exit": 2, "remote": shown or None,
        "gh": _gh_said(out, err),
        "message": f"backend 'github' could not tell which repository holds the specs — "
                   f"`gh repo view` failed ({_gh_said(out, err)}) and origin "
                   f"({shown or 'absent'}) is not a github.com remote; add one, or pick the "
                   f"repository with `gh repo set-default`"
                   + (" or with `specs.store.github.repository`" if unproven else ""),
    }
