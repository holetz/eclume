"""The two test rules of a repository that declares them, in one file.

**At the commit** (`main`), where the repository declares `shared.git.testRequired` (`code` and
`tests` glob lists, `mode` `warn` | `block`). Absent, nothing is judged. Run by the shipped
`commit-msg` githook after `commit-msg.py`, because only that hook has the subject and the staged
files together. A commit is a task's when the checked-out branch is a `plan/<id>-…` or
`<type>/<id>-…` branch and the subject is that branch, or on the latter `<type>(<scope>)`, a colon
and a task id (`1.2`): `record`, `conclude` and `merge` subjects are not judged. A staged set
touching a `code` glob and no `tests` glob is warned about (`warn`, the default) or refused with
exit 1 (`block`); a staged file matching `tests` is a test even when it also matches `code`. A value
that cannot judge is warned about and judges nothing; any error of the hook itself lets the commit
through. Runs as `python3 -I test-required.py <message file>` from the worktree root.

**In the session** (`decide`, run by `dispatch.py`), where `proof.cost.scopes` is declared (the
`tests` block of `rules.json`). It warns and never blocks:

* `PreToolUse` of a shell: a `close` or `ci` run while a narrower `task` scope is declared is warned
  about; any test run (a declared scope, or `cq proof run <scope>`) clears the edit marker;
* `PostToolUse` of an edit: a code file leaves the marker `quenching-test-pending` in the git dir;
* `Stop`: a marker still there is removed and told to the agent, once.

`opencode-guard` applies the same rules from the same file (`testRun` in `judge.ts`). Imports
nothing of `cq`.
"""
import importlib.util
import json
import os
import re
import subprocess
import sys

KEY = "shared.git.testRequired"
MODES = ("warn", "block")
MARKER = "quenching-test-pending"
SHELLS = ("bash", "powershell")
SLOT = re.compile(r"(?<!\$)(?:<[\w.-]+>|\{[\w.-]+\})")
# What a slot reads as once the scope is tokenized: `<path>` itself would read as two redirections.
HOLE = "__slot__"
# An option that selects what runs, so it stands for the target of the slot.
SELECTORS = ("--affected", "--lf", "--last-failed")
PYTHON = re.compile(r"(python[0-9.]*|py)(\.exe)?")
TASK_ID = re.compile(r"\d+(?:\.\d+)*\s")
SEMANTIC = re.compile(r"[a-z]+(?:\([^)]*\))?!?")


def warn(text: str) -> None:
    sys.stderr.write(f"test-required: warning: {text}\n")


def _load(name: str):
    """A sibling body or `_rules.py`, loaded once per process by path."""
    key = "quenching_hook_" + name.strip("_").replace("-", "_")
    module = sys.modules.get(key)
    if module is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
        spec = importlib.util.spec_from_file_location(key, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        sys.modules[key] = module
    return module


def glob_regex(glob: str) -> re.Pattern:
    """`*` and `?` stay inside a path segment, `**` crosses them, `**/` also matches no directory."""
    out, i = [], 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif glob.startswith("**", i):
            out.append(".*")
            i += 2
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        elif glob[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def declared(value) -> tuple[list, list, str] | None:
    """`(code, tests, mode)` compiled, or None (warned) when the declaration cannot judge."""
    if not isinstance(value, dict):
        warn(f"{KEY} is not an object; nothing was judged")
        return None
    lists = []
    for name in ("code", "tests"):
        item = value.get(name)
        if not (isinstance(item, list) and item and all(isinstance(g, str) and g for g in item)):
            warn(f"{KEY}.{name} is not a non-empty list of globs; nothing was judged")
            return None
        lists.append([glob_regex(g) for g in item])
    mode = value.get("mode", "warn")
    if mode not in MODES:
        warn(f"{KEY}.mode is not one of {', '.join(MODES)}; nothing was judged")
        return None
    return lists[0], lists[1], mode


def is_task_commit(root: str, subject: str) -> bool:
    branch = _load("commit-msg").current_branch(root)
    constants = _load("_rules").constants(root)
    # A `rules.json` of an older deploy carries no `workBranch`.
    pattern = constants.get("workBranch") or constants["planBranch"]
    if not branch or not re.fullmatch(pattern, branch):
        return False
    prefix, _, text = subject.partition(": ")
    named = prefix == branch or (not branch.startswith("plan/") and bool(SEMANTIC.fullmatch(prefix)))
    return named and bool(TASK_ID.match(text))


def staged(root: str) -> list[str]:
    # `-z`: a newline-separated list quotes a name with an accent, which then matches no glob
    done = subprocess.run(["git", "diff", "--cached", "--name-only", "-z", "--diff-filter=ACMR"],
                          cwd=root, capture_output=True, check=True)
    return [name for name in done.stdout.decode("utf-8", errors="replace").split("\0") if name]


def judge(root: str, message: str) -> tuple[str, str] | None:
    """`(mode, why)` when the commit breaks the rule, else None; warnings go to stderr."""
    rules = _load("_rules")
    value = rules.git(root).get(KEY.rpartition(".")[2])
    if rules.unreadable():
        warn("rules.json is unreadable; the commit was not judged")
    if value is None:
        return None
    parsed = declared(value)
    if parsed is None:
        return None
    code, tests, mode = parsed
    lines = _load("commit-msg").message_lines(message)
    subject = next((line.strip() for line in lines if line.strip()), "")
    if not is_task_commit(root, subject):
        return None
    files = staged(root)
    if any(r.match(f) for f in files for r in tests):
        return None
    touched = [f for f in files if any(r.match(f) for r in code)]
    if not touched:
        return None
    patterns = ", ".join(value["tests"])
    return mode, (f"a task commit changes code ({', '.join(touched[:3])}"
                  f"{', …' if len(touched) > 3 else ''}) with no test beside it: stage a file "
                  f"matching one of {KEY}.tests ({patterns})")


def _words(shell, words: list[str], redirects: bool) -> list[str] | None:
    """The segment from its program on, with `bash`, `sh`, `./` and the interpreter's version set
    aside; None for a syntax check (`bash -n`)."""
    words = shell.command_words(words if redirects else shell.without_redirects(words))
    if words and shell.program(words[0]) in ("bash", "sh"):
        words = words[1:]
        while words and words[0].startswith("-"):
            if "n" in words[0]:
                return None
            words = words[1:]
    if not words:
        return []
    first = words[0][2:] if words[0].startswith("./") else words[0]
    if PYTHON.fullmatch(shell.program(first)):
        first = "python"
    return [first, *words[1:]]


def _segments(shell, command: str, depth: int = 0) -> list[list[str]]:
    """The command's segments, the script of a `sh -c` read as more of them."""
    found = []
    for words in shell.segments(shell.tokens_of(command)):
        inner = shell.command_words(words)
        if depth < 3 and len(inner) > 2 and shell.program(inner[0]) in ("bash", "sh") and inner[1] == "-c":
            found += _segments(shell, inner[2], depth + 1)
        else:
            found.append(words)
    return found


def _match(want: list[str], words: list[str], options: bool) -> int | None:
    """How many of `words` the declared words `want` take, or None. A slot takes one word that is
    not an option; with `options`, options may sit before any later word."""
    at = 0
    for index, expected in enumerate(want):
        head, hole, tail = expected.partition(HOLE)
        while True:
            if at >= len(words):
                return None
            word = words[at]
            if hole:
                if word in SELECTORS or (not (not head and word.startswith("-"))
                                         and len(word) > len(head) + len(tail)
                                         and word.startswith(head) and word.endswith(tail)):
                    break
            elif word == expected or (not index and "/" in expected and word.endswith("/" + expected)):
                break
            if not (options and index and word.startswith("-")):
                return None
            at += 1
        at += 1
    return at


def _extra(shell, scope: str, segments: list[list[str]]) -> list[list[str]]:
    """For each place the command runs `scope`, the words that follow it there."""
    holed, holes = SLOT.subn(HOLE, scope)
    redirects = any(set(word) & set("<>") and set(word) <= set("<>&|") for word in shell.tokens_of(holed))
    want = [_words(shell, part, redirects) for part in _segments(shell, holed)]
    if not want or not all(want) or want[0][0].startswith(HOLE):
        return []
    got = [_words(shell, part, redirects) for part in segments]
    found = []
    for start in range(len(got) - len(want) + 1):
        taken = None
        for wanted, words in zip(want, got[start:]):
            taken = None if words is None else _match(wanted, words, bool(holes))
            if taken is None:
                break
        if taken is not None:
            found.append(words[taken:])
    return found


def _proof_run(shell, segments: list[list[str]]) -> list[str]:
    """The scope of every `cq proof run <scope>` of the command."""
    found = []
    for part in segments:
        words = _words(shell, part, False) or []
        if words and words[0] == "python":
            words = words[1:]
        if len(words) > 3 and shell.program(words[0]) in ("cq", "cq.cmd") and words[1:3] == ["proof", "run"] \
                and words[3] in ("task", "close", "ci"):
            found.append(words[3])
    return found


def test_run(command: str, scopes: dict) -> tuple[bool, bool]:
    """`(a test run, a run wider than the task scope)`."""
    shell = _load("guard-shell")
    segments = _segments(shell, command)
    task = scopes.get("task")
    verbs = _proof_run(shell, segments)
    ran = bool(verbs)
    wide = bool(task) and any(verb != "task" for verb in verbs)
    if task and _extra(shell, task, segments):
        return True, wide
    for name in ("close", "ci"):
        scope = scopes.get(name)
        found = _extra(shell, scope, segments) if scope else []
        if not found:
            continue
        ran = True
        if task and scope != task and any(all(word.startswith("-") for word in rest) for rest in found):
            wide = True
    return ran, wide


def _root(start: str) -> str | None:
    walk = os.path.realpath(start)
    while not os.path.exists(os.path.join(walk, ".git")):
        parent = os.path.dirname(walk)
        if parent == walk:
            return None
        walk = parent
    return walk


def _marker(root: str) -> str:
    """The marker in the worktree's git dir, so it dirties no tree and no worktree shares it."""
    git = os.path.join(root, ".git")
    if os.path.isfile(git):
        with open(git, encoding="utf-8") as handle:
            git = os.path.join(root, handle.read().partition("gitdir:")[2].strip())
    return os.path.join(git, MARKER)


def _is_code(root: str, rel: str) -> bool:
    if rel.startswith(("../", ".git/", ".quenching/")) or rel == "..":
        return False
    rules = _load("_rules")
    declared_globs = rules.git(root).get(KEY.rpartition(".")[2])
    if isinstance(declared_globs, dict):
        globs = [glob for name in ("code", "tests") for glob in declared_globs.get(name) or []
                 if isinstance(glob, str)]
        if globs:
            return any(glob_regex(glob).match(rel) for glob in globs)
    return os.path.splitext(rel)[1].lower() not in (rules.constants(root).get("testDocs") or [])


def _scopes(root: str) -> dict:
    scopes = _load("_rules").tests(root).get("scopes")
    return scopes if isinstance(scopes, dict) else {}


def _answer(event: str, text: str) -> dict:
    return {"systemMessage": text,
            "hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}


def _edited(event: dict, cwd: str) -> None:
    edits = _load("guard-edits")
    for path, _change in edits.changes_of(edits.arguments_of(event)):
        full = os.path.realpath(os.path.join(cwd, path))
        root = _root(os.path.dirname(full))
        if root and _scopes(root) and _is_code(root, os.path.relpath(full, root).replace(os.sep, "/")):
            with open(_marker(root), "a", encoding="utf-8"):
                pass


def _ran(raw: str, cwd: str) -> dict:
    command, _ = _load("guard-shell").event_of(raw)
    root = _root(cwd)
    scopes = _scopes(root) if command and root else {}
    if not scopes:
        return {}
    ran, wide = test_run(command, scopes)
    if ran and os.path.exists(_marker(root)):
        os.remove(_marker(root))
    if not wide:
        return {}
    return _answer("PreToolUse", f"test-required: this run is wider than one task needs: while a task "
                                 f"is open use `{scopes['task']}` (`proof.cost.scopes.task`); the close "
                                 f"and CI scopes are right at the close of the spec.")


def _stop(event: dict, cwd: str) -> dict:
    root = None if event.get("stop_hook_active") else _root(cwd)
    if not root or not os.path.exists(_marker(root)):
        return {}
    scopes = _scopes(root)
    os.remove(_marker(root))
    if not scopes:
        return {}
    command = scopes.get("task") or scopes.get("close") or scopes.get("ci")
    return _answer("Stop", f"test-required: code changed and no test ran since: run `{command}` over "
                           f"what you touched, or say why it does not apply.")


def decide(raw: str) -> dict:
    try:
        event = json.loads(raw)
        cwd = event.get("cwd") or os.getcwd()
        name = event.get("hook_event_name")
        if name == "Stop":
            return _stop(event, cwd)
        args = event.get("tool_input", event.get("toolArgs"))
        args = json.loads(args) if isinstance(args, str) and args.startswith("{") else args
        if isinstance(args, dict) and isinstance(args.get("command"), str) and name != "PostToolUse" \
                and str(event.get("tool_name") or event.get("toolName") or "").lower() in SHELLS:
            return _ran(raw, cwd)
        if name == "PostToolUse":
            _edited(event, cwd)
    except Exception:
        pass
    return {}


def main(argv: list[str]) -> int:
    try:
        with open(argv[0], encoding="utf-8", errors="replace") as handle:
            found = judge(os.getcwd(), handle.read())
    except Exception as exc:
        warn(f"the commit was not judged: {exc}")
        return 0
    if found is None:
        return 0
    mode, why = found
    if mode == "block":
        sys.stderr.write(f"test-required: refused: {why}\n")
        return 1
    warn(why)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
