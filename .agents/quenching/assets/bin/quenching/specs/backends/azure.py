"""The `az` transport: one call and its refusals, the project the checkout points at, and what the
Azure Boards card needs from a board. The card (`specs/cards.py`) and the reader of the old store
(`specs/legacy/azure.py`) use it; no spec is kept in a work item."""
from __future__ import annotations

import json
import os
import re
import time
from urllib.parse import unquote

from quenching.common.cache import cache_path
from quenching.common.git import _git, time_left, tool_timeout_s
from quenching.common.config import config_name_for
from quenching.common.io import write_text
from quenching.common.leak import shown_error
from quenching.common.remote import azure_org, azure_target, host_provider, remote_host, without_credentials
from quenching.common.tools import spawn_argv
from quenching.specs.backends.base import (BackendRefusal, parse_retry_after,
                                           refuse_write)
from quenching.specs import store


# OURS, never one of az's: the binary is not on PATH, so no process ever started. Same
# number and same meaning as `GH_MISSING`, kept separate so neither constant becomes the
# other's by accident.
AZ_MISSING = 127
# OURS, like `AZ_MISSING`: the call hit the timeout, so the outcome of a write is UNKNOWN.
AZ_TIMEOUT = 124
AZ_MAX_ATTEMPTS = 3
AZ_RETRY_BACKOFF = (0.25, 0.5)
# Azure DevOps' own application id. `az rest` issues a token for whatever `--resource` names,
# and the default (ARM) is rejected by dev.azure.com — this is the audience the API accepts,
# and it is a constant of the service rather than of any organisation.
AZ_DEVOPS_RESOURCE_ID = "499b84ac-1321-427f-aa17-267ca6975798"

# `az` does NOT have gh's exit 4 — it answers almost everything with exit 1 and says why in
# stderr, so the split into remedies is made on what it SAID rather than on the code. Each
# tuple is (fragment lowercased, refusal code, remedy), tried in order; the first match
# wins, so the more specific fragments come first.
AZ_STDERR_SIGNALS = (
    ("az extension add", "sp-az-extension-missing",
     "run `az extension add --name azure-devops`"),
    ("is not in the 'az' command group", "sp-az-extension-missing",
     "run `az extension add --name azure-devops`"),
    ("az devops login", "sp-az-unauthenticated", "run `az devops login`"),
    ("az login", "sp-az-unauthenticated", "run `az login`"),
    ("before you can run azure devops commands", "sp-az-unauthenticated",
     "run `az devops login`"),
    ("tf400813", "sp-az-unauthenticated",
     "the identity is authenticated but not authorised for this project"),
    # Captured from az 2.88 by running `az boards query` with no defaults set. It reaches
    # this table only when the defaults vanish BETWEEN `resolve_azure_project` and the call
    # — otherwise resolution refuses first, with `sp-az-no-project`, which is why both
    # carry the same code and the same remedy.
    ("must be specified", "sp-az-no-project",
     "run `az devops configure --defaults organization=https://dev.azure.com/<org> "
     "project=<project>`"),
    # The PATCH endpoint's own vocabulary. A consolidated write is all-or-nothing, so these
    # two take the document edit down with them — which is exactly why each carries the
    # remedy for ITS cause instead of arriving as one anonymous `sp-az-api-error`.
    ("the type changed without a value", "sp-az-format-uncoupled",
     "the multilineFieldsFormat op travelled without its own System.Description value — "
     "`azure_patch_body` couples them, so reaching this means the coupling broke"),
    ("rule error", "sp-az-rule-error",
     "the process rejected a field value — check `azureColumns`/`azureStates` against what "
     "this project's board actually allows; nothing was written"),
)


def azure_cache_path(org: str, project: str) -> str:
    """Where this org+project's resolutions are remembered, BETWEEN processes.

    OUTSIDE THE REPOSITORY, always. A cache in the tree is committed, travels to another
    machine and to another checkout, and a stale entry there points at a work item that was
    recreated — writing somebody else's card while looking exactly like a hit. The user cache
    directory is per-machine by construction, which is the property that matters.

    IT IS NOT A STORE. `spec-backend.md` §Granular reading already admits a cache inside
    `cq specs` on three conditions — it is not authoritative, nothing outside the CLI reads
    it, and the backend stays the source of truth. Crossing processes changes none of those;
    what it changes is that a wrong entry now survives the process that wrote it, which is
    why every reader here re-validates against what came back rather than trusting the hit.

    Keyed by org and project so two projects in one org never see each other's answers."""
    import hashlib
    key = hashlib.sha256(f"{org}\n{project}".encode()).hexdigest()[:16]
    return cache_path("azure", f"{key}.json")


def azure_cache_read(org: str, project: str) -> dict:
    """What was remembered, or `{}` — an unreadable or corrupt cache is a miss, never a
    failure. Nothing here is authoritative, so there is nothing to refuse over."""
    try:
        with open(azure_cache_path(org, project), encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            return {}
        data.pop("slugs", None)
        return data
    except (OSError, json.JSONDecodeError):
        return {}


def azure_cache_write(org: str, project: str, **entries) -> None:
    """Merge `entries` into the cache. A write that cannot happen is silently nothing: the
    cache only ever saves a call, so failing to save one is not worth a refusal."""
    path = azure_cache_path(org, project)
    data = azure_cache_read(org, project)
    data.pop("slugs", None)
    data.update(entries)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_text(path, json.dumps(data))
    except OSError:
        pass


def _az_transient(code: int, stdout: str, stderr: str) -> bool:
    """Whether a failed `az` call may succeed if the same request is tried again."""
    if code == AZ_TIMEOUT:
        return True
    text = f"{stdout}\n{stderr}".lower()
    return ("rate limit" in text or "too many requests" in text
            or bool(re.search(r"\b(?:429|500|502|503|504)\b", text)))


def _az_option(argv: tuple[str, ...], *names: str, default: str = "") -> str:
    for i, token in enumerate(argv):
        if token in names and i + 1 < len(argv):
            return argv[i + 1]
        for name in names:
            if token.startswith(name + "="):
                return token.split("=", 1)[1]
    return default


def _az_is_read(argv: tuple[str, ...]) -> bool:
    """Whether an `az` call only reads, and is therefore safe to repeat.

    `az rest` is a GET unless `--method` says otherwise. `devops invoke` against the
    `workitemsbatch` resource is a POST by transport but a pure read by meaning, so it is
    admitted. `boards query` and `work-item show` read; everything unrecognised counts as a
    write, because the guard that uses this must fail closed."""
    if not argv:
        return False
    if argv[0] == "rest":
        return _az_option(argv, "--method", "-m", default="get").lower() == "get"
    if argv[0] == "devops":
        if len(argv) > 1 and argv[1] == "invoke":
            return (_az_option(argv, "--http-method", default="GET").upper() == "GET"
                    or _az_option(argv, "--resource") == "workitemsbatch")
        return len(argv) > 1 and argv[1] == "configure" and "--list" in argv \
            or argv[:3] == ("devops", "project", "show")
    if argv[0] == "repos":
        return len(argv) > 1 and argv[1] == "show"
    if argv[0] == "boards":
        return argv[1:2] == ("query",) or argv[1:3] == ("work-item", "show")
    return False


def _az_run(cwd: str, *argv: str, stdin: str | None = None) -> tuple[int, str, str]:
    """Exit code, stdout AND stderr of one `az` command.

    A SIBLING of `_gh_run` for the same reason that one is a sibling of `_git_run`: the two
    CLIs fail differently, and here the difference is that `az` has no dedicated
    "unauthenticated" exit code — it says so in stderr and exits 1, the same as an API
    error. Flattening them would tell a human to check the project name when the real fix is
    `az devops login`.

    `--only-show-errors` suppresses az's upgrade notices and preview warnings, which
    otherwise land in stderr and would be quoted back as the reason a call failed.

    A missing binary comes back as `AZ_MISSING` rather than as an exception, so the failure
    a user is most likely to hit stays an ordinary return value.

    60s and not git's 30, matching `_gh_run`: this is a round trip to dev.azure.com."""
    import subprocess
    # `az` expands a value opening with `@` into the CONTENT of that file, so a title like
    # `@/etc/hostname` would publish a local file as the work item's title.
    title = next((argv[i + 1] for i, a in enumerate(argv[:-1]) if a == "--title"), "")
    title = next((a[len("--title="):] for a in argv if a.startswith("--title=")), title)
    if title.startswith("@"):
        raise BackendRefusal({
            "code": "sp-az-bad-title", "exit": 2,
            "message": "a title opening with `@` is read by `az` as a file path; "
                       f"start it with another character — got {title[:40]!r}"})
    reads = _az_is_read(argv)
    if not reads:
        refuse_write("az", argv)
    if not os.path.isdir(cwd):
        return 1, "", f"not a directory: {cwd}"
    # ONLY READS ARE REPEATED, exactly as in `_gh_run`: a timeout can fire after Azure
    # accepted a create, and repeating it would make a second work item.
    max_attempts = AZ_MAX_ATTEMPTS if reads else 1
    env = store.subprocess_env("azure")
    for attempt in range(1, max_attempts + 1):
        try:
            out = subprocess.run(spawn_argv(["az", *argv, "--only-show-errors"]), capture_output=True,
                                 text=True, encoding="utf-8", errors="replace", timeout=tool_timeout_s(), cwd=cwd, input=stdin,
                                 env=env)
            code, stdout, stderr = out.returncode, out.stdout, out.stderr
        except FileNotFoundError as e:
            return AZ_MISSING, "", str(e)
        except subprocess.TimeoutExpired as e:
            detail = e.stderr or str(e) or "az command timed out"
            if isinstance(detail, bytes):
                detail = detail.decode(errors="replace")
            code, stdout, stderr = AZ_TIMEOUT, "", str(detail)
        except (OSError, ValueError, subprocess.SubprocessError) as e:   # noqa: BLE001
            return 1, "", str(e)
        if code == 0 or attempt == max_attempts or not _az_transient(code, stdout, stderr):
            return code, stdout, stderr
        delay = parse_retry_after(stderr, stdout)
        delay = AZ_RETRY_BACKOFF[attempt - 1] if delay is None else delay
        if (left := time_left()) is not None and left <= delay:
            return code, stdout, stderr
        time.sleep(delay)
    return code, stdout, stderr


def _az_said(stdout: str, stderr: str) -> str:
    """The one line worth quoting back from a failed `az` call.

    Unlike `gh`, `az` puts the whole story in stderr and prefixes it with `ERROR: `. Stdout
    is read as a fallback only, for the calls that fail with a JSON body and an empty
    stderr."""
    for line in (stderr or "").splitlines():
        line = line.strip()
        if not line:
            continue
        return shown_error(line[6:].strip() if line.upper().startswith("ERROR:") else line)
    head = next((ln.strip() for ln in (stdout or "").splitlines() if ln.strip()), "")
    return shown_error(head) or "az failed without saying why"


def az_refusal(action: str, code: int, stdout: str, stderr: str) -> dict:
    """Every way an `az` call can fail, as an exit-2 refusal a human can act on.

    FIVE OUTCOMES, FIVE REMEDIES — one more than the `gh` transport has, because `az boards`
    lives in an extension that is not installed by default. A human whose `az` is installed
    and logged in still gets "not recognised" until they add it, and telling them to log in
    again would be the wrong remedy delivered confidently.

    The `code == 0` branch is reached only by `_az`'s single-item calls (show/create/update),
    which never legitimately print nothing on success. It is never reached for the WIQL
    query: measured on this org (az 2.89.0 + azure-devops 1.0.6), a query that matches zero
    work items and a query whose macro failed to resolve are byte-identical — exit 0, empty
    stdout, empty stderr — so refusing there on emptiness alone would refuse the ordinary
    "no specs yet" case exactly as often as the fault it exists to catch. `_az`'s caller
    decides which shape it asked for; this function only renders the refusal once asked.

    Always exit 2, always a refusal and never a finding: nothing was read and nothing was
    written."""
    if code == AZ_MISSING:
        return {
            "code": "sp-az-missing", "exit": 2, "action": action,
            "message": "backend 'azure-boards' needs the Azure CLI and it is not on PATH — "
                       "install `az` (https://aka.ms/azure-cli), then run "
                       "`az extension add --name azure-devops` and `az devops login`; no "
                       "spec was read or written",
        }
    if code == AZ_TIMEOUT:
        return {
            "code": "sp-az-timeout", "exit": 2, "action": action,
            "message": f"`az` timed out while {action}; if that was a write its outcome is "
                       f"UNKNOWN and it was not retried — re-read the work item before "
                       f"writing again",
        }
    if code == 0:
        return {
            "code": "sp-az-empty-response", "exit": 2, "action": action,
            "message": f"`az boards` exited 0 while {action} but printed nothing — a "
                       f"single-item call never legitimately returns empty, so the response "
                       f"was cut short; nothing was written",
        }
    said = _az_said(stdout, stderr)
    haystack = f"{stderr or ''}\n{stdout or ''}".lower()
    for fragment, refusal_code, remedy in AZ_STDERR_SIGNALS:
        if fragment in haystack:
            return {
                "code": refusal_code, "exit": 2, "action": action, "az": said,
                "message": f"azure-boards refused {action} — {remedy}; az said: {said}",
            }
    return {
        "code": "sp-az-api-error", "exit": 2, "action": action, "az": said, "azExit": code,
        "message": f"azure devops refused {action} — az said: {said}",
    }


# The refusal of `resolve_azure_project` that only the person can settle. `boards_gate` lets code be
# published under it: no Boards is read or written, and the publication reports it.
AZ_DESTINATION_CONFLICT = "sp-az-destination-conflict"
_GUID_RE = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


def _machine_defaults(cwd: str) -> tuple[tuple[str, str], dict]:
    """`(organization, project)` as `az devops configure` holds them on this machine, each empty
    when unset. A local read: `az` answers it from its own configuration file."""
    code, out, err = _az_run(cwd, "devops", "configure", "--list")
    if code != 0:
        return ("", ""), az_refusal("resolving the organization and project", code, out, err)
    defaults = {}
    for line in (out or "").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            defaults[key.strip().lower()] = value.strip()
    return (defaults.get("organization", ""), defaults.get("project", "")), {}


def _project_name(cwd: str, org: str, project: str) -> tuple[str, dict]:
    """The NAME of `project`, which a default or a URL may hold as a GUID.

    `--project` routing accepts either, but `azure_query_wiql`'s `[System.TeamProject] = '<value>'`
    compares against the field's own text value, which is always the name; a GUID there answers
    `sp-az-api-error` ("not found in hierarchy") on every listing.

    CACHED, because this answer does not change, and the call to ask costs 0,5s of `az` startup on
    every process. The cache is keyed on the RAW value, so a changed default is a different key
    and resolves again."""
    cached = azure_cache_read(org, project).get("projectName")
    if cached:
        return cached, {}
    code, out, err = _az_run(cwd, "devops", "project", "show", "--project", project,
                             "--org", org, "--output", "json")
    if code != 0:
        return "", az_refusal("resolving the project's name", code, out, err)
    try:
        name = json.loads(out or "null").get("name") or project
    except json.JSONDecodeError:
        name = project
    azure_cache_write(org, project, projectName=name)
    return name, {}


def _destination_conflict(cwd: str, origin: tuple[str, str], default: tuple[str, str]) -> dict:
    """The refusal when `origin` and the machine's default name different Boards: both
    destinations, and the two keys with the values that settle it for each."""
    def keys(org: str, project: str) -> str:
        return (f"`specs.store.azure.organization`: {json.dumps(org, ensure_ascii=False)} and "
                f"`specs.store.azure.project`: {json.dumps(project, ensure_ascii=False)}")
    org, project = default[0] or origin[0], default[1] or origin[1]
    unset = " and ".join(n for n, v in zip(("organization", "project"), default) if not v)
    return {
        "code": AZ_DESTINATION_CONFLICT, "exit": 2,
        "origin": {"organization": origin[0], "project": origin[1]},
        "machineDefault": {"organization": default[0] or None, "project": default[1] or None},
        "message": f"two Azure Boards fit this repository: `origin` names {origin[0]}, project "
                   f"'{origin[1]}', and the default of `az devops configure` on this machine is "
                   f"{org}, project '{project}'"
                   + (f" (it sets no {unset}; that part repeats `origin`)" if unset else "")
                   + f". Declare the right one in {config_name_for(cwd)}. To use `origin`: "
                   f"{keys(*origin)}. To use the machine's default: {keys(org, project)}. "
                   "Nothing was read from or written to Azure Boards",
    }


def _project_of_origin(cwd: str, org: str, project: str) -> tuple[tuple[str, str], dict]:
    """`(organization, project)` of an Azure `origin`, refused when a default this machine sets
    names another one: that default used to decide, so following `origin` in silence would move
    the cards, and a known id would address somebody else's item."""
    (default_org, default_project), refusal = _machine_defaults(cwd)
    if refusal:
        return ("", ""), refusal
    default_org, default_project = azure_org(default_org), unquote(default_project)
    same = default_project.casefold() == project.casefold()
    named = ""
    if not same and _GUID_RE.fullmatch(default_project):
        default_project, refusal = _project_name(cwd, default_org or org, default_project)
        named = default_project
    elif not same and default_project and _GUID_RE.fullmatch(project):
        project, refusal = _project_name(cwd, org, project)
        named = project
    if refusal:
        return ("", ""), {**refusal, "message": refusal["message"] + "; declaring "
                          "`specs.store.azure.organization` and `specs.store.azure.project` "
                          "settles it without that lookup"}
    if any(theirs and theirs.casefold() != ours.casefold()
           for theirs, ours in ((default_org, org), (default_project, project))):
        return ("", ""), _destination_conflict(cwd, (org, project), (default_org, default_project))
    if not named:
        named, refusal = _project_name(cwd, org, project)
    return ((org, named), {}) if not refusal else (("", ""), refusal)


def resolve_azure_project(cwd: str) -> tuple[tuple[str, str], dict]:
    """`(organization, project)` for this checkout, or a refusal.

    Three sources, in order: the pair `specs.store.azure` declares, alone; the organization and
    project an Azure `origin` names, as long as no default of `az devops configure` contradicts
    them (`_project_of_origin`); and, only when `origin` is not Azure (Boards beside GitHub code),
    those defaults.

    Never guesses. An Azure `origin` that names no project is a refusal, and missing defaults are
    a refusal naming the exact command that sets them, because a wrong answer here does not fail:
    it reads and writes somebody else's board."""
    declared, refusal = store.declared_store(cwd)
    if refusal:
        return ("", ""), refusal
    if "azure" in declared:
        return (declared["azure"]["organization"], declared["azure"]["project"]), {}
    remote = _git(cwd, "remote", "get-url", "origin").strip()
    target = azure_target(remote)
    if target:
        return _project_of_origin(cwd, *target[:2])
    if host_provider(remote_host(remote)) == "azure-boards":
        return ("", ""), {
            "code": "sp-az-no-project", "exit": 2, "missing": "organization and project",
            "message": f"origin ({without_credentials(remote)}) is on Azure DevOps but names no "
                       "organization and project; declare `specs.store.azure.organization` and "
                       "`specs.store.azure.project`; no spec was read or written",
        }
    (org, project), refusal = _machine_defaults(cwd)
    if refusal:
        return ("", ""), refusal
    if not org or not project:
        missing = " and ".join(n for n, v in (("organization", org), ("project", project))
                               if not v)
        return ("", ""), {
            "code": "sp-az-no-project", "exit": 2, "missing": missing,
            "message": f"backend 'azure-boards' has no default {missing} — run "
                       f"`az devops configure --defaults organization=https://dev.azure.com/"
                       f"<org> project=<project>`; no spec was read or written",
        }
    name, refusal = _project_name(cwd, org, project)
    return ((org, name), {}) if not refusal else (("", ""), refusal)


# The remedy every publication gate names. `--allow-no-subscriptions` because an Azure DevOps
# identity often holds no Azure subscription, and a bare `az login` then ends without a usable
# account. The person runs it in their own terminal: a device code is never relayed by an agent.
AZ_LOGIN_REMEDY = ("run `az login --allow-no-subscriptions` yourself, in your own terminal, and "
                   "try again; no device code is ever started or relayed for you")
# What `az rest` says when the Entra token is missing, expired or revoked, or when the service
# answers 401: none of it carries the `az login` fragment `AZ_STDERR_SIGNALS` matches.
_AZ_TOKEN_SIGNALS = ("aadsts", "401", "unauthorized", "please run", "token", "credential")


def azure_boards_preflight(cwd: str) -> dict:
    """`{}` when this identity holds an Azure DevOps token that READS the resolved project's
    Boards, else an exit-2 refusal — asked before anything is published.

    The branch push authenticates through git's credential manager and the card through `az`,
    so a push can land and the card write after it answer 401: a published branch with no spec
    record and no PR. One `az rest` GET (the area root, a few hundred bytes) proves both halves
    at once — the token for `AZ_DEVOPS_RESOURCE_ID`, the audience every `az rest` here uses, and
    read access to the project the cards are written to — for about half a second. Read-only:
    `_az_run` admits a GET under the read-only transport and repeats it on a transient error."""
    (org, project), refusal = resolve_azure_project(cwd)
    if refusal:
        return refusal
    from urllib.parse import quote
    uri = (f"{org.rstrip('/')}/{quote(project)}/_apis/wit/classificationnodes/areas"
           "?$depth=0&api-version=7.1")
    code, out, err = _az_run(cwd, "rest", "--method", "get", "--uri", uri,
                             "--resource", AZ_DEVOPS_RESOURCE_ID)
    if code == 0:
        return {}
    action = f"reading the Azure Boards of {project!r} before publishing"
    found = az_refusal(action, code, out, err)
    text = f"{err or ''}\n{out or ''}".lower()
    if found["code"] in ("sp-az-unauthenticated", "sp-az-api-error") and (
            found["code"] == "sp-az-unauthenticated" or any(s in text for s in _AZ_TOKEN_SIGNALS)):
        found.update(code="sp-az-unauthenticated", remedy=AZ_LOGIN_REMEDY,
                     message=f"Azure Boards of {project!r} is not reachable with this identity, "
                             f"so nothing was published — {AZ_LOGIN_REMEDY}; az said: "
                             f"{found.get('az', '')}")
    else:
        found["message"] = f"{found['message']}; nothing was published"
    return found


AZ_PREDECESSOR_REL = "System.LinkTypes.Dependency-Reverse"
# the same type as `az boards work-item relation add` takes it: it resolves the displayed name
AZ_PREDECESSOR_NAME = "Predecessor"
_AZ_URL_ID = re.compile(r"/(\d+)/?$")


def azure_predecessor_links(relations: list[dict]) -> dict[int, int]:
    """`{predecessor id: index in the item's relations}` for its predecessor links only.

    The id is read off the tail of the relation's url; any other relation type (parent,
    `ArtifactLink`) and any url that does not end in an id is not a predecessor and is left out."""
    links: dict[int, int] = {}
    for index, rel in enumerate(relations or []):
        if rel.get("rel") != AZ_PREDECESSOR_REL:
            continue
        m = _AZ_URL_ID.search(str(rel.get("url") or ""))
        if m:
            links.setdefault(int(m.group(1)), index)
    return links


def _boards_api(cwd: str, org: str, action: str, *argv: str) -> dict:
    """One `az devops invoke` read over the `boards` resource of the team, parsed."""
    code, out, err = _az_run(cwd, "devops", "invoke", "--area", "work", "--resource", "boards",
                             "--route-parameters", *argv, "--org", org, "--output", "json")
    if code != 0 or not (out or "").strip():
        raise BackendRefusal(az_refusal(action, code, out, err))
    try:
        return json.loads(out) or {}
    except json.JSONDecodeError as error:
        raise BackendRefusal({
            "code": "sp-az-bad-response", "exit": 2, "action": action,
            "message": f"`az` exited 0 while {action} but its output is not JSON: {error}",
        }) from error


def azure_board_field(cwd: str, org: str, project: str, team: str | None, type_name: str) -> str:
    """The team's Kanban column field, `WEF_<guid>_Kanban.Column`, of the board that takes
    `type_name`, the card's own resolved type: allowed mappings are per type.

    FOUND, NEVER GUESSED: the guid is per TEAM. This asks the team for every board it has and keeps
    the one whose `allowedMappings` names the type. The answer is kept between processes, keyed by
    the team and the type, because asking costs 1 + N calls (2,8 s on a team with six boards)."""
    cache_key = f"boardField:{team}:{type_name}"
    cached = azure_cache_read(org, project).get(cache_key)
    if cached:
        return cached
    if not team:
        raise BackendRefusal({
            "code": "sp-az-no-team", "exit": 2,
            "message": f"the Azure Boards card needs `team` declared in {config_name_for(cwd)}'s "
                       "`azurePlacement` to resolve the board's column field — a board belongs to a "
                       "team, and this tool never guesses which one",
        })
    place = (f"project={project}", f"team={team}")
    for row in _boards_api(cwd, org, "listing the team's boards", *place).get("value") or []:
        board = row.get("id")
        if not board:
            continue
        detail = _boards_api(cwd, org, f"reading board '{row.get('name')}'", *place, f"id={board}")
        if any(type_name in m for m in (detail.get("allowedMappings") or {}).values()):
            field = ((detail.get("fields") or {}).get("columnField") or {}).get("referenceName")
            if field:
                azure_cache_write(org, project, **{cache_key: field})
                return field
    raise BackendRefusal({
        "code": "sp-az-no-board", "exit": 2,
        "message": f"no board for team '{team}' accepts work item type '{type_name}' — check "
                   "azurePlacement.team and workItemType",
    })


# `workItemType`'s default. Measured against this org's own process guide: `User Story` is
# the standard card for Story work, and `Issue` — the type this constant named before — is
# documented there as OPTIONAL, for bugs of lesser severity. A default is what a repo that
# declared nothing receives, and receiving "minor bug" on a Power BI panel that reads the
# type is a silent error, not a neutral one. `azurePlacement.workItemType` overrides this for
# a Scrum or CMMI process, whose equivalent is named differently — the same process-dependence
# `azureStates` already carries.
AZ_SPEC_TYPE = "User Story"
