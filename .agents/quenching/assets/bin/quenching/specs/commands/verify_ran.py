"""`cq specs verify-ran` — the filter of a `verify:` chain: a test run that executed no test is no
proof of its task.

The input goes on as it arrives. A last `cq-verify-exit:<n>` line, which the chain echoes after the
command, is taken out and `n` is the exit when it is not zero: behind a pipe the command's own code
would otherwise give way to this one's. Otherwise 1 when a runner's summary was read and no test
executed, else 0."""
from __future__ import annotations

import re

from quenching.common.output import say as print
from quenching.common.output import stderr, stdin, stdout
from quenching.specs.parse.run_counts import RunCounts

_STATUS = re.compile(rb"cq-verify-exit:(\d+)\r?\n?\Z")

_REFUSAL = ("verify-ran: the runner reports no test executed (none collected, or all skipped), so "
            "the task is not proved. Leave it unchecked, make at least one test run (the missing "
            "dependency or environment variable, or the selection) and run the chain again; where "
            "no test can run here, report the task blocked on a required proof that cannot run.")


def cmd_verify_ran(args, root: str, out) -> int:
    counts, status, echo = RunCounts(), 0, stdout().buffer
    for line in iter(stdin().buffer.readline, b""):
        if match := _STATUS.search(line):
            status, line = int(match[1]), line[:match.start()]
        echo.write(line)
        echo.flush()
        counts.feed(line.decode("utf-8", errors="replace"))
    if status:
        return status
    if counts.seen and not counts.executed:
        print(_REFUSAL, file=stderr())
        return 1
    return 0
