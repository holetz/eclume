"""`cq proof run <task|close|ci>`: run the command the project declares, and record what it proved.

The record (`.quenching/gate/record.json`) is what `cq git pr merge` accepts in place of a CI. It is
written here only when this verb ran the command itself, to its end, on a tree that was clean before
and after, with HEAD in the same commit: no argument carries an exit code. It prevents a mistake, not
a forgery, since anyone who can write the file can write anything in it.

The command runs with no shell. `split` refuses what a shell would interpret, so that an operator
never hides a red step; a project that wants a shell says `bash -c '…'` in its declaration.
"""
from __future__ import annotations

import contextlib
import datetime
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import unicodedata

from quenching.common.config import config_name_for, find_repo_root, repository_document
from quenching.common.git import _git_run, _kill_tree
from quenching.common.output import stderr
from quenching.common.scopes import RECORDED_AS, SCOPES
from quenching.config.ci import GATE_RECORD, GATE_RECORD_SCHEMA
from quenching.proof.checks import _TARGET_SLOT
from quenching.proof.config import _cost

MIN_FREE_BYTES = 512 * 2**20
TMP_OVERRIDE = "QUENCHING_TEST_TMPDIR"
TAIL_LINES = {True: 5, False: 40}
_LINE_MAX = 300
_TAIL_BYTES = 64 * 1024
# Stands for the target while the command is read: a character no declaration holds.
_SLOT = "\ue000"
# The option after which a shell reads one word as its script.
_SCRIPT_OPTION = re.compile(r"-\w*c")
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
# What a wrapper answers for a child ended by SIGINT, SIGKILL or SIGTERM.
_KILLED = (130, 137, 143)


class RunRefusal(ValueError):
    """Nothing ran; `payload` says why."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.payload = {"code": code, "message": message}


def _shell_character(command: str) -> str | None:
    """The first character of `command` a shell would interpret, or None. Single quotes protect
    everything, double quotes everything but `$` and the backtick, a backslash the next one."""
    quote, start, escaped = "", True, False
    for char in command:
        if escaped:
            escaped, start = False, False
            continue
        if char == "\\" and quote != "'":
            escaped = True
        elif quote:
            if char == quote:
                quote = ""
            elif quote == '"' and char in "$`":
                return char
        elif char in "'\"":
            quote = char
        elif char in "|&;<>()$`*?[]{}\n" or (start and char in "~#"):
            return char
        start = not quote and char.isspace()
    return None


def _reads_as_shell(text: str) -> bool:
    """Whether a shell given `text` unquoted would read more in it than one plain word."""
    return any(char.isspace() or char in "'\"\\" for char in text) or _shell_character(text) is not None


def split(command: str, target: str | None = None) -> tuple[dict[str, str], list[str]]:
    """`(environment, argv)` of a declared command, its slot filled by `target` as part of one word."""
    text = _TARGET_SLOT.sub(_SLOT, command) if target is not None else command
    char = _shell_character(text)
    if char:
        raise RunRefusal("pf-run-shell", f"`{command}` needs a shell for {char!r}, and the command runs "
                         "without one: put it in a script, or declare `bash -c '…'`")
    try:
        words = shlex.split(text)
    except ValueError as exc:
        raise RunRefusal("pf-run-shell", f"`{command}` cannot be read: {exc}") from exc
    if target is not None:
        for before, word in zip(["", *words], words):
            script = _SCRIPT_OPTION.fullmatch(before) or _reads_as_shell(word.replace(_SLOT, ""))
            if _SLOT in word and script and _reads_as_shell(target):
                raise RunRefusal("pf-run-target", f"`{command}` puts the target inside a script, where a shell would "
                                 f"interpret {target!r}: give a plain path, or declare the slot as a word of its own")
        words = [word.replace(_SLOT, target) for word in words]
    env: dict[str, str] = {}
    while words and _ASSIGNMENT.match(words[0]):
        name, _, value = words.pop(0).partition("=")
        env[name] = value
    if not words:
        raise RunRefusal("pf-run-shell", f"`{command}` names no program")
    return env, words


def _program(name: str, root: str, path: str | None) -> str:
    """The file `name` runs: from `root` when it carries a directory, else from the PATH."""
    if os.path.dirname(name):
        name = os.path.join(root, name)
    found = shutil.which(name, path=path)
    if not found:
        raise RunRefusal("pf-run-program-missing", f"`{name}` was not found, or cannot be executed")
    return found


def _in_ram(path: str) -> bool:
    """Whether `path` is on a tmpfs, by the longest mount point of `/proc/mounts` that holds it."""
    try:
        with open("/proc/mounts", encoding="utf-8", errors="replace") as handle:
            rows = [line.split()[1:3] for line in handle if len(line.split()) > 2]
    except OSError:
        return False
    real, best = os.path.realpath(path), ("", "")
    for mount, kind in rows:
        mount = mount.replace("\\040", " ")
        if (real == mount or real.startswith(mount.rstrip("/") + "/")) and len(mount) >= len(best[0]):
            best = (mount, kind)
    return best[1] == "tmpfs"


def _usable(path: str) -> bool:
    """Whether a run may live in `path`: writable, with room, and not mounted `noexec`."""
    try:
        if shutil.disk_usage(path).free < MIN_FREE_BYTES:
            return False
        with tempfile.NamedTemporaryFile(prefix=".quenching-exec-", dir=path) as probe:
            os.chmod(probe.name, 0o700)
            return os.access(probe.name, os.X_OK)
    except OSError:
        return False


def temp_parent() -> str:
    """Where the run's temporary directory is made: the override, a RAM disk with room, or the
    system's own."""
    override = os.environ.get(TMP_OVERRIDE)
    if override:
        if not os.path.isdir(override) or not os.access(override, os.W_OK):
            raise RunRefusal("pf-run-temp", f"{TMP_OVERRIDE}={override} is not a directory this run can write")
        return override
    for path in (os.environ.get("XDG_RUNTIME_DIR"), "/dev/shm"):
        if path and os.path.isdir(path) and _in_ram(path) and _usable(path):
            return path
    return tempfile.gettempdir()


def _tree(root: str) -> tuple[str | None, bool]:
    """`(HEAD, clean)`. The untracked files under `.quenching/` are the tool's own, not the project's."""
    code, head, _err = _git_run(root, "rev-parse", "--verify", "HEAD^{commit}")
    if code != 0:
        return None, False
    code, out, _err = _git_run(root, "status", "--porcelain", "-z", "--untracked-files=all",
                               "--ignore-submodules=none", raw=True)
    changes = [entry for entry in out.split("\0") if entry and not entry.startswith("?? .quenching/")]
    return head.strip(), code == 0 and not changes


def _gate_directory(root: str) -> str:
    """`.quenching/gate/`, which ignores itself: the log never dirties a target's tree."""
    path = os.path.join(root, os.path.dirname(GATE_RECORD))
    os.makedirs(path, exist_ok=True)
    ignore = os.path.join(path, ".gitignore")
    if not os.path.exists(ignore):
        with open(ignore, "w", encoding="utf-8") as handle:
            handle.write("*\n")
    return path


def _take(path: str) -> tuple[bool, dict | None]:
    """`(present, record)` the command left at `path`, which is removed: only `_settle` writes it."""
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
    except FileNotFoundError:
        return False, None
    except (OSError, ValueError):
        text = ""
    _remove(path)
    try:
        record = json.loads(text)
    except ValueError:
        record = None
    return True, record if isinstance(record, dict) else None


def _remove(path: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)


def _settle(scope: str, code: int, before: tuple, after: tuple, left: tuple) -> tuple[dict | None, str]:
    """`(record, why there is none)`. A record the command left only narrows this one: its scope
    stays unless it is wider, and its red stays red."""
    if code < 0 or code in _KILLED:
        return None, "the command was killed"
    if before[0] is None:
        return None, "git names no commit here"
    if not before[1]:
        return None, "the tree was not clean before the run"
    if after[0] != before[0]:
        return None, "HEAD moved during the run"
    if not after[1]:
        return None, "the tree was not clean after the run"
    recorded = RECORDED_AS[scope]
    present, own = left
    if present:
        if (not own or own.get("schema") != GATE_RECORD_SCHEMA or own.get("head") != before[0]
                or own.get("dirty") is not False or not isinstance(own.get("scope"), str)
                or type(own.get("exit")) is not int):
            return None, "the command left a record that does not prove this commit"
        code = code or own["exit"]
        recorded = recorded if own["scope"] == "full" else own["scope"]
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"schema": GATE_RECORD_SCHEMA, "head": before[0], "exit": code, "scope": recorded,
            "dirty": False, "date": now, "by": "cq proof run"}, ""


def _write(path: str, record: dict) -> None:
    scratch = f"{path}.{os.getpid()}.tmp"
    with open(scratch, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(record, indent=2) + "\n")
    os.replace(scratch, path)


def _tail(path: str, lines: int) -> list[str]:
    with open(path, "rb") as handle:
        handle.seek(max(0, os.path.getsize(path) - _TAIL_BYTES))
        text = handle.read().decode("utf-8", errors="replace")
    return [line[:_LINE_MAX] for line in text.splitlines()[-lines:]]


@contextlib.contextmanager
def _terminable():
    """SIGTERM ends the run as Ctrl-C does, so the command never outlives this process."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def stop(number, _frame):
        raise SystemExit(128 + number)

    held = signal.signal(signal.SIGTERM, stop)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, held)


def _execute(argv: list[str], root: str, env: dict[str, str], log: str) -> int:
    """The command's exit, its whole output in `log`; interrupted, its processes end first."""
    with open(log, "wb") as output:
        process = subprocess.Popen(argv, cwd=root, env=env, stdin=subprocess.DEVNULL,
                                   stdout=output, stderr=subprocess.STDOUT)
        try:
            return process.wait()
        except BaseException:
            _kill_tree(process)
            process.wait()
            raise


def _declaration(root: str, scope: str, target: str | None) -> tuple[dict, str]:
    """`(the cost contract, the scope's command)` from the repository's own layer."""
    if scope not in SCOPES:
        raise RunRefusal("pf-run-scope", f"`{scope}` is not a scope: {', '.join(SCOPES)}")
    document, info, refusal = repository_document(root)
    if refusal:
        raise RunRefusal(refusal["code"], refusal["message"])
    if info.get("unparseable"):
        raise RunRefusal("pf-config-invalid", f"the repository's configuration does not parse: {info['unparseable']}")
    proof = document.get("proof") if isinstance(document, dict) else None
    cost, error = _cost(proof.get("cost") if isinstance(proof, dict) else None)
    if error:
        raise RunRefusal(error["code"], error["message"])
    command = (cost or {}).get("scopes", {}).get(scope)
    if not command:
        raise RunRefusal("pf-run-undeclared", f"the repository declares no `proof.cost.scopes.{scope}`: declare "
                         f"there the command it runs, in {config_name_for(root)}")
    assert cost is not None
    slot = scope == "task" and _TARGET_SLOT.search(unicodedata.normalize("NFC", command))
    if slot and (not target or target.startswith("-")):
        raise RunRefusal("pf-run-target", f"`{command}` takes the file or directory to test: "
                         "cq proof run task <path>")
    if target is not None and not slot:
        raise RunRefusal("pf-run-target", f"the `{scope}` scope takes no target: `{command}` has no slot for it")
    return cost, unicodedata.normalize("NFC", command)


def run(root: str, scope: str, target: str | None = None) -> tuple[dict, int]:
    """Run one declared scope and return `(payload, exit)`; raises `RunRefusal` before anything runs."""
    root = find_repo_root(root)
    cost, command = _declaration(root, scope, target)
    assigned, argv = split(command, target)
    argv[0] = _program(argv[0], root, assigned.get("PATH", os.environ.get("PATH")))
    parent = None if cost.get("tempRoot") == "system" else temp_parent()
    recorded = scope in RECORDED_AS
    log = os.path.join(_gate_directory(root), f"{scope}.log")
    record_path = os.path.join(root, GATE_RECORD)
    before = _tree(root)
    if recorded and not before[1]:
        print("proof run — the tree is not clean: this run will record no proof", file=stderr(), flush=True)
    print(f"proof run — {scope}: {command}\n  log: {log}", file=stderr(), flush=True)
    temporary = tempfile.mkdtemp(prefix="quenching-run-", dir=parent) if parent else None
    env = {**os.environ, **(dict.fromkeys(("TMPDIR", "TEMP", "TMP"), temporary) if temporary else {}), **assigned}
    if recorded:
        _remove(record_path)
    started = time.monotonic()
    ended = False
    try:
        with _terminable():
            code = _execute(argv, root, env, log)
        ended = True
    except OSError as exc:
        raise RunRefusal("pf-run-program-missing", f"`{argv[0]}` could not start: {exc}") from exc
    finally:
        if temporary:
            shutil.rmtree(temporary, ignore_errors=True)
        if recorded and not ended:
            _remove(record_path)
    green = code == 0
    payload = {"ok": green, "scope": scope, "command": command, "exit": code,
               "seconds": round(time.monotonic() - started, 1), "log": log,
               "tail": _tail(log, TAIL_LINES[green])}
    if recorded:
        record, why = _settle(scope, code, before, _tree(root), _take(record_path))
        if record:
            _write(record_path, record)
            payload["ok"] = green = record["exit"] == 0
        payload["record"] = record
        if why:
            payload["noRecord"] = why
    if not green:
        if cost.get("rerun"):
            payload["rerun"] = cost["rerun"]
        if temporary and any("No space left on device" in line for line in payload["tail"]):
            payload["hint"] = (f"the temporary directory was in {parent}: set {TMP_OVERRIDE} to a larger one, "
                               "or declare `proof.cost.tempRoot` as `system`")
    return payload, 0 if green else 1


def human(payload: dict) -> str:
    """The result last, where an agent's cut output still shows it."""
    lines = [*payload["tail"], "", f"proof run — {payload['scope']}: "
             f"{'passed' if payload['ok'] else 'FAILED'} (exit {payload['exit']}, {payload['seconds']}s)",
             f"  log: {payload['log']}"]
    record = payload.get("record")
    if record:
        lines.append(f"  recorded: {record['scope']} scope, exit {record['exit']}, commit {record['head'][:9]}")
    elif "noRecord" in payload:
        lines.append(f"  no proof recorded: {payload['noRecord']}")
    for key, label in (("rerun", "to repeat only what failed"), ("hint", "hint")):
        if key in payload:
            lines.append(f"  {label}: {payload[key]}")
    return "\n".join(lines)
