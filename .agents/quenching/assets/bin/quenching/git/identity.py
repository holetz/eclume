"""`cq git identity` — judge the author and committer emails against the declared allowlist
(`shared.gitIdentity.allowedEmails`), and nothing else. The hooks `cq deploy` ships call it:
`--staged` from `pre-commit`, `--pre-push --remote <name>` from `pre-push` with git's ref lines on
stdin. Exit 0 clean or undeclared, 1 findings, 2 a malformed declaration (fail closed).

`cq git leak` — the leak scanner of `cq security leak` as those same hooks run it. It lives here
because the `security` package is optional in a target and this one is not. `shared.git.leakCheck`
decides: `warn` (the default) says what it found and exits 0, `block` exits `LEAK_REFUSED`. The scan
runs in a process of its own, with a time limit: however it ends without an answer, the verb says so
in one line and exits 0. `LEAK_REFUSED` is not 1, the code Python itself leaves with when it breaks."""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys

from quenching.common import identity, leak
from quenching.common.git import run_network
from quenching.common.output import emit, refuse
from quenching.common.remote import without_credentials


def cmd_identity(args) -> int:
    root = os.getcwd()
    try:
        allow = identity.load_allowlist(root)
    except identity.AllowlistInvalid as invalid:
        return refuse(identity.refusal(invalid), args.json)
    mode = "pre-push" if args.pre_push else "staged"
    hook_input = sys.stdin.read() if args.pre_push else ""
    try:
        found = identity.findings(mode, root, allow, hook_input, args.remote)
    except subprocess.CalledProcessError as failed:
        return refuse({"code": "identity-git-failed",
                       "message": f"git failed while reading identities: "
                                  f"{without_credentials(failed.stderr or '').strip()}"}, args.json)
    payload = {"ok": not found, "mode": mode, "declared": allow is not None,
               "allowedEmails": allow or [], "findings": [f.as_dict() for f in found]}
    text = (f"identity gate ({mode}): no {identity.KEY} declared; nothing judged"
            if allow is None else identity.render("identity gate", mode, found))
    emit(args.json, payload, text)
    return 1 if found else 0


LEAKS_SHOWN = 20
LEAK_REFUSED = 10       # the one code the shipped hooks take as a refusal
LEAK_SECONDS = 60       # a commit of 2,000 files takes about 3
_SCAN = ("import sys; sys.path.insert(0, sys.argv[1]); from quenching.git.identity import scan_leaks; "
         "sys.exit(scan_leaks(sys.argv[2], sys.argv[3], sys.argv[4] == 'json'))")


def _one_line(failed: Exception) -> str:
    text = failed.stderr if isinstance(failed, subprocess.CalledProcessError) else str(failed)
    return " ".join(leak.shown_error(text or type(failed).__name__).split())[:300]


def cmd_leak(args) -> int:
    """Run `scan_leaks` apart, so that nothing that breaks or hangs in it reaches the hook."""
    mode = "pre-push" if args.pre_push else "staged"
    packages = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    # `-P`: the repository being judged is the current directory, and its modules are not ours.
    argv = [sys.executable, "-P", "-c", _SCAN, packages, mode, args.remote or "",
            "json" if args.json else "text"]
    try:
        done = run_network(argv, timeout=LEAK_SECONDS,      # it reads the hook's own stdin
                           env={**os.environ, "PYTHONIOENCODING": "utf-8:replace"})
        out, err = (text.decode("utf-8", errors="replace") for text in (done.stdout, done.stderr))
        code = done.returncode
        if code not in (0, LEAK_REFUSED):
            raise RuntimeError((err.strip().splitlines() or [f"the scan exited {code}"])[-1])
    except subprocess.TimeoutExpired:
        code, out, err = _unjudged(args, mode, f"the scan took more than {LEAK_SECONDS} s")
    except Exception as failed:
        code, out, err = _unjudged(args, mode, _one_line(failed))
    with contextlib.suppress(OSError):      # a closed stderr changes no answer
        print(err, end="", file=sys.stderr)
    print(out, end="")
    return code


def _unjudged(args, mode: str, why: str) -> tuple[int, str, str]:
    text = f"leaks were not judged: {why}"
    if args.json:
        return 0, json.dumps({"ok": True, "mode": mode, "judged": False, "warnings": [text],
                              "findings": []}) + "\n", ""
    return 0, "", f"leak check: warning: {text}\n"


def scan_leaks(mode: str, remote: str, as_json: bool) -> int:
    root, push = os.getcwd(), mode == "pre-push"
    action, found, warnings, judged = "warn", [], [], True
    try:
        from quenching.common.governance import LEAK_KEY, leak_mode
        action, warnings = leak_mode(root)
        pats = leak.patterns(root, require_denylist=False)
        found = (leak.scan_push(root, sys.stdin.read(), pats, remote or None) if push
                 else leak.scan_staged(root, pats))
    except Exception as failed:     # the hook goes on: a check that broke never holds a commit
        judged = False
        warnings = [*warnings, f"leaks were not judged: {_one_line(failed)}"]
    refused = bool(found) and action == "block"
    lines = [f"leak check: warning: {text}" for text in warnings]
    if found:
        carrier = "push" if push else "commit"
        lines.append(f"leak check: {'refused' if refused else 'warning'}: {len(found)} possible "
                     f"leak(s) in this {carrier}"
                     + ("" if refused else f"; it goes on, because {LEAK_KEY} is not `block`"))
        lines += [f"  {finding.render()}" for finding in found[:LEAKS_SHOWN]]
        if len(found) > LEAKS_SHOWN:
            lines.append(f"  … and {len(found) - LEAKS_SHOWN} more")
        lines.append("leak check: remove the content"
                     + (" from the commit that carries it" if push else "")
                     + "; revoke a real credential, never only delete it")
    if as_json:
        emit(True, {"ok": not refused, "mode": mode, "leakCheck": action, "judged": judged,
                    "warnings": warnings, "findings": [f.as_dict() for f in found]}, "")
    elif lines:
        print("\n".join(lines), file=sys.stderr)
    return LEAK_REFUSED if refused else 0
