"""Read how many tests a run executed, off the summary lines its runner prints.

Executed is passed, failed, errored, xfailed or xpassed; skipped, deselected, todo and incomplete
are not. Each pattern is anchored to the whole line, and a line that is no runner's summary says
nothing."""
from __future__ import annotations

import re

_ANSI = re.compile(r"\x1b(?:\[[0-9;?]*[A-Za-z]|\][^\x07\x1b]*(?:\x07|\x1b\\))")

_PYTEST = re.compile(r"(?:=+ )?(no tests ran|\d+ [a-z]+(?: [a-z]+)?(?:, \d+ [a-z]+(?: [a-z]+)?)*)"
                     r" in \d+(?:\.\d+)?s(?: \([\d:]+\))?(?: =+)?")
_PYTEST_RAN = ("passed", "failed", "error", "errors", "xfailed", "xpassed")
_PYTEST_IDLE = ("skipped", "deselected")

_UNITTEST_RAN = re.compile(r"Ran (\d+) tests? in \d+\.\d+s")
_UNITTEST_END = re.compile(r"(?:OK|FAILED|NO TESTS RAN)(?: \((.*)\))?")

_JEST = re.compile(r"Tests:\s+((?:\d+ [a-z]+, )*\d+ total)")
_VITEST = re.compile(r"\s+Tests  (no tests|\d+ [a-z ]+(?:\| \d+ [a-z ]+)*\(\d+\))")

# One summary per line: the pattern, and the tests it says ran.
_LINES = (
    # jest and vitest told to pass with no test file
    (re.compile(r"No (?:test files|tests) found, exiting with code 0"), lambda m: 0),
    # node --test, TAP and spec reporters
    (re.compile(r"(?:#|ℹ) tests \d+"), lambda m: 0),
    (re.compile(r"(?:#|ℹ) (?:pass|fail) (\d+)"), lambda m: int(m[1])),
    # go test, one line per package
    (re.compile(r"\?\s+\S+\s+\[no test files\]"), lambda m: 0),
    (re.compile(r"(?:ok  |FAIL)\t\S+\t(?:\(cached\)|\d+\.\d+s)(.*)"),
     lambda m: 0 if "[no tests to run]" in m[1] else 1),
    # cargo test
    (re.compile(r"test result: \w+\. (\d+) passed; (\d+) failed; \d+ ignored; (\d+) measured;.*"),
     lambda m: int(m[1]) + int(m[2]) + int(m[3])),
    # dotnet test: console logger, terminal logger and the two "nothing matched" lines
    (re.compile(r"(?:Passed|Failed|Skipped)!\s+- Failed:\s+(\d+), Passed:\s+(\d+), Skipped:.*"),
     lambda m: int(m[1]) + int(m[2])),
    (re.compile(r"Test summary: total: \d+, failed: (\d+), succeeded: (\d+), skipped:.*"),
     lambda m: int(m[1]) + int(m[2])),
    (re.compile(r"No test (?:matches the given testcase filter|is available in) .*"), lambda m: 0),
    # Maven surefire and failsafe
    (re.compile(r"(?:\[\w+\] )?No tests to run\."), lambda m: 0),
    (re.compile(r"(?:\[\w+\] )?Tests run: (\d+), Failures: \d+, Errors: \d+, Skipped: (\d+)(?:,.*)?"),
     lambda m: int(m[1]) - int(m[2])),
    # PHPUnit
    (re.compile(r"No tests executed!"), lambda m: 0),
    (re.compile(r"OK \((\d+) tests?, \d+ assertions?\)"), lambda m: int(m[1])),
    (re.compile(r"Tests: (\d+), Assertions: \d+((?:, [A-Za-z ]+: \d+)*)\."),
     lambda m: int(m[1]) - sum(map(int, re.findall(r"(?:Skipped|Incomplete): (\d+)", m[2])))),
)


def _counted(pairs: list[str], words: tuple[str, ...]) -> int:
    """The sum of the `<n> <word>` items whose word is one of `words`."""
    return sum(int(number) for number, word in (item.split(" ", 1) for item in pairs)
               if word in words)


class RunCounts:
    """Fed one output line at a time; `seen` once any summary was read, `executed` their sum."""

    def __init__(self) -> None:
        self.seen = False
        self._executed = 0
        self._unittest: int | None = None      # `Ran N tests`, until its status line

    @property
    def executed(self) -> int:
        return self._executed + (self._unittest or 0)

    def _add(self, ran: int) -> None:
        self.seen = True
        self._executed += max(ran, 0)

    def feed(self, line: str) -> None:
        line = _ANSI.sub("", line).rstrip()
        if match := _UNITTEST_RAN.fullmatch(line):
            self._add(self._unittest or 0)
            self._unittest = int(match[1])
        elif self._unittest is not None and (match := _UNITTEST_END.fullmatch(line)):
            skipped = re.search(r"skipped=(\d+)", match[1] or "")
            ran, self._unittest = self._unittest - (int(skipped[1]) if skipped else 0), None
            self._add(ran)
        elif match := _PYTEST.fullmatch(line):
            if match[1] == "no tests ran":
                self._add(0)
                return
            items = match[1].split(", ")
            if any(item.split(" ", 1)[1] in _PYTEST_RAN + _PYTEST_IDLE for item in items):
                self._add(_counted(items, _PYTEST_RAN))
        elif match := _JEST.fullmatch(line):
            self._add(_counted(match[1].split(", "), ("passed", "failed")))
        elif match := _VITEST.fullmatch(line):
            body = match[1].rsplit(" (", 1)[0]
            self._add(0 if body == "no tests" else
                      _counted(body.split(" | "), ("passed", "failed", "expected fail")))
        else:
            for pattern, ran in _LINES:
                if match := pattern.fullmatch(line):
                    self._add(ran(match))
                    return
