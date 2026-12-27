---
type: standard
title: Test run cost
description: What a run may write, how many workers it may take and how much of the suite each tier runs — one temp root outside the repository, a git configuration of the run's own, a shared worker budget and three scopes, with a narrow local gate that never replaces CI
resource: AGENTS.md
tags: [tests, performance, gate, temp, workers, ci]
generated: { by: quenching/7.5.0, at: 2026-11-06T00:00:00Z }
audience: both
authority: current
source: spec 2181 — the measured baseline, the temp-root matrix and the three tiers; spec 2183 — the three tiers as three different proofs
maintainer: quenching
---

# Test run cost

A run costs what it writes and what it runs. Left alone, a suite writes hundreds of megabytes of
temporary files per run and pays itself in full for a one-line change. The rules below keep the gate
cheap without making it narrower: what changes is where the bytes go and how much of the suite each
tier runs — never whether the gate runs.

## One temp root, outside the repository

A run resolves **one** temp root and points `TMPDIR`/`TEMP`/`TMP` at it before the runner starts, so
every temporary file, every worker and every child process inherits it with no test edited. The root
is chosen RAM-first — a writable tmpfs that allows executing a temporary program and has free space
— and falls back to the system temp directory with a notice. Each run creates its own directory
under that root and removes it on exit, including on `SIGINT` and `SIGTERM`.

Two consequences follow, and both are rules:

- **A test never creates a temp path of its own.** A test-local root escapes the one directory the
  cleanup removes and outlives the run.
- **Nothing a later step must read lives inside that directory.** A coverage artifact written there
  is deleted before the report is combined; it belongs beside the gate's other evidence.

## A git configuration of the run's own

The run writes its own git configuration under the temp root and exports it, so a developer's hooks,
signing and `init.defaultBranch` never reach a test, while the repository's own configuration still
outranks it. A test that shells out to `git` therefore sees the same world on every machine, and the
gate stops failing for reasons that live in `~/.gitconfig`.

## A worker budget, not a worker count

Parallelism is bounded for the machine, not chosen per invocation. Concurrent gates divide the
available cores through one shared budget held by a kernel lock, and a nested run executes serially
inside its parent's quota instead of queuing behind it. A run that takes every core turns two
concurrent gates into two slow gates: the measured contention case here ran 399 s against 227 s once
the workers were bounded.

## A CI run nobody needs

A new commit on a pull request cancels the run of the old one; a run that releases or deploys is left
to finish. Every job has a time limit a little above its usual duration, so a stuck one does not hold
a runner for hours.

## Coverage is measured where it is cheap

The floor needs one measured run of the whole suite per commit, not one in every cell of a matrix.
Measure in the cell where coverage costs least, usually the newest runtime, and run the others
unmeasured. In this plugin's own repository, the measured cell on an older interpreter took 608 s
against 170 s unmeasured on the newest one, and was the whole wall time of CI.

## Three tiers, one gate

The gate stays the only gate; what changes is what each stage proves. A task pays for the evidence
its own change needs, the close pays for the branch, and CI pays for the whole suite. A narrower
scope never replaces CI: the merge still waits for a green full run, or, under an integration
branch, for that branch's PR check.

| Stage | Proof | Suite |
| --- | --- | --- |
| a task | targeted — the file or directory the task touched | that file or directory's tests, their expensive layer included |
| a spec's close | the branch — the diff's selection | the same selection inside the whole gate, the coverage floor reported `SKIPPED` |
| CI and the release | the whole suite | everything, the floor enforced |

A task's `verify:` is not the repository gate. The gate is the close's proof and the branch's
contract; the cadence it runs at is the spec's `verification` policy — `per-task`, `per-section` or
`end-of-plan`, declared once per spec — never encoded in a task's command.

**A task scope has a slot for the target**, `<word>` or `{word}`: `npm test -- <path>`. A command
with no slot is the same for every task, so it can only be the whole suite or a selection by diff,
and a selection by diff grows with the branch. `<path>` is where the task puts the test file or
directory it touched.

**A named target keeps its expensive layer.** Deferring it is for a run nobody aimed, such as the
branch's selection; a task on a file of that layer would otherwise run nothing. A break in another
area shows at the close instead of at the task: that is the accepted price of the narrower scope.

The selector maps each source surface to the tests that cover it, adds the tests whose direct
imports reach a changed module, and takes the diff from the merge base plus the working tree plus
untracked files. It answers "the whole suite" whenever it cannot be sure — a global file, a path no
rule covers, a rule naming a test that no longer exists, an unresolvable base — and prints the
reason instead of guessing.

## The batch: the whole suite on the integration branch

Under an integration branch specs merge on the affected scope, so a regression the selection missed
stays there until the promotion, mixed with every spec merged since. The batch closes that gap: the
`ci` scope run on the integration branch, nightly or after a number of merged specs, whichever the
target declares. It is a cadence of the `ci` scope, not a fourth scope, and the full gate before a
release stays as it is.

A red run has to reach a queue somebody reads, and a run that did not end green is red, a timeout
and a cancellation included. A gate also checks what is not a test (a coverage floor, doctors); the
search below applies only when tests failed.

A red batch owes the culprit: the failure reproduced, the merges since the last green batch
bisected with one step per spec and only the failing tests run, and a captured spec that names the
merge, the failing tests and the reproduction. CI writes no spec; a session captures it with
`/quenching-specs create`.

### Finding the culprit

`<red>` is the commit of the red run and `<green>` that of the last green one; the junit report of
the red run names the failing tests. Work in a temporary clone, so the checkout in use never moves,
and keep the probe outside it, so no checkout changes it:

```sh
git clone -q <repository> <dir>/clone && cd <dir>/clone && git switch -q --detach <red>
```

```sh
#!/bin/sh
# <dir>/probe.sh <test node id> <file with the collection errors of <red>, maybe empty>
id=$1 red_error=$2 file=${1%%::*}
export PYTHONDONTWRITEBYTECODE=1
run="python3 -m pytest -o addopts= -p no:cacheprovider -p no:randomly -q"
[ -f "$file" ] || exit 0
listed=$($run --collect-only "$file" 2>&1)
case $? in
  0) printf '%s\n' "$listed" | grep -qxF -- "$id" || exit 0 ;;
  5) exit 0 ;;
  *) here=$(printf '%s\n' "$listed" | grep '^E ')
     [ -n "$here" ] && [ "$here" = "$(cat "$red_error")" ] && exit 1
     exit 125 ;;
esac
$run "$id"
case $? in 0) exit 0 ;; 1) exit 1 ;; *) exit 125 ;; esac
```

For each failing test on its own, because two can have two culprits:

```sh
# at <red>: run the test three times; one pass means unstable, and the search stops
python3 -m pytest -o addopts= -q <id>
python3 -m pytest -o addopts= -q --collect-only <file of the id> | grep '^E ' > <dir>/red-error
git switch -q --detach <green> && sh <dir>/probe.sh <id> <dir>/red-error   # must exit 0
git bisect start --first-parent <red> <green>
git bisect run sh <dir>/probe.sh <id> <dir>/red-error
git log -1 --format=%s refs/bisect/bad
git bisect reset
```

Each rule answers a mistake a bare `git bisect run` makes:

- **Reproduce before searching.** An unstable test starts no search.
- **A probe that fails at `<green>`** means the range does not hold the regression.
- **Whether the test exists comes first.** An absent file or id is good. Pytest's exit 4 says
  nothing: a broken import gives it too.
- **A collection error is bad when `<red>` has the same one**; any other is skipped with 125.
- **A failure that does not reproduce alone** is run with the whole selection and the seed the red
  run recorded, or reported as not isolated.
- **No stale bytecode and no inherited options**: both can change the verdict of a step.

Another runner keeps the rules and changes the commands. From the culprit to its spec: a merge
commit's subject carries the branch, whose name has the spec's id; a squash commit gives the PR and
its title, and the spec is looked up there.

## A suite split in parts

A suite too slow for one job runs as parallel jobs, and one final job sums them: it is the check a
ruleset requires and the merge reads.

- **The final job always runs and is red unless every part ended in success.** A skipped required
  check counts as passed.
- **The unit of a part is the test file**, so fixtures shared inside a file stay in one job.
- **A measured run is not split**: a coverage floor cannot be proved on a piece.

## A narrower selection is proved before it is adopted

A selector that runs less has to lose no failing test on replayed red runs and save enough suite time
to pay for the risk. Measure both on the last few hundred merges before changing it. In this plugin's
own repository, one attempt lost a real failure and, once corrected, saved no time.

## A slow test is cut by its own cause

A test is not split among workers, so the slowest one sets a floor for every run that selects it.
Cut what makes it slow, keeping its cases and assertions, and check that it still fails with the
protected behaviour removed. A time bound lets load hide the defect: count work done instead.

## The evidence

Measured in spec 2181 on this plugin's own suite, before and after: with `-n auto` the suite went
from 688.6 MB written and 54,538 write operations in 63.0 s to 1.7 MB and 1,536 operations in 44.7 s;
the whole gate from 723.2 MB and 57,985 operations in 89.2 s to 36.3 MB and 3,002 operations in
79.8 s, the remainder being the documentation build. A task-sized diff ran 89 tests in 3.07 s
against 27.98 s for the whole suite.

## Adopting it in a target

The runner belongs to the target, and the plugin never installs one. What a target declares is the
contract, in `.agents/quenching.json`:

```json
{"proof": {"cost": {
  "tempRoot": "isolated",
  "workers": "auto",
  "scopes": {"task": "…", "close": "…", "ci": "…"}}}}
```

`tempRoot` is `isolated` (outside the repository, removed when the run ends) or `system`; `workers`
is `auto` or a positive integer; `scopes` names the three commands. `cq proof doctor` grades the
declaration and reports `pf-cost-undeclared` for what is missing, `pf-temp-shared` for a `system`
root, `pf-scope-wide` when the close scope is the CI scope, and `pf-task-wide` when the task scope is
the close scope or has no slot for the target (one name with no space or comma inside and no `$`
before it, so `${VAR}` and `{unit,int}` are not slots). The values are rendered into the generated proof README, so the declaration and the
file a reader opens cannot drift apart.

**A selector of the target's own gives every generated file a rule.** The files the deploy writes
are listed under `files` in `.agents/.quenching-deploy.json`: read them from there instead of typing
a list, and give each one the tests that read it, or declare that none does. A generated file no
rule covers either runs the whole suite on every plugin update or, in a selector that does not fail
open, runs nothing.

These are judgement findings, not repairs: moving a temp root, adding a diff selector, choosing a
narrower close scope and narrowing a task scope are changes to the target's runner, and the align
reports them with the command that closes them instead of editing the runner.

### Running a declared scope

`cq proof run <task|close|ci>` runs the declared command, keeps its whole output in
`.quenching/gate/<scope>.log` and prints only the end, so a session does not pay for the log. Declare
`"rerun"` beside `scopes` with the command that repeats only what failed (`npx jest
--onlyFailures`): a red run names it.

On a clean tree, `close` and `ci` also leave the record that `cq git pr merge` accepts where the
project does not demand CI (`shared.ci.enforce`): `ci` for any branch, `close` only for the
integration branch.

### The PR check as the closing check

A target whose PR check already runs the gate on the head merged into its base can name that check
in `AGENTS.md` as the closing check. `conclude` then waits for it instead of running the same gate
locally, under the conditions of `quenching-specs` `specs-conclude/step-7-gate.md` §The CI as the
closing gate. The proof align and its status say which check qualifies and whether it is named; the
owner writes the line, or writes that the local gate closes the specs.

The trade-off: the machine stops paying for the gate, and the merge starts waiting for the check. A
queued or slow runner delays the close, and a failure shows on the PR instead of in the session.
Without any PR check, the local gate is the only proof before the merge.

In this plugin's own repository, the local gate ran 296 times for 36.4 hours in the 12 days before
2026-12-23 and 5 times for 0.2 hours in the 3 days after, with more than 200 merges in those 3 days.
The second window is short.
