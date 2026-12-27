# Proof front gate contract

<!-- rules -->

A proof align reads this file to decide measured scope, coverage floors,
failure collection, order evidence, CI parity, run cost and conditional operations-entry-point proof.

## The six gate rules

### 1. Measured surface and floor

The gate declares every source root it measures and associates each coverage floor with that root.
Coverage belongs to its own source root.

`pf-unmeasured-surface` is raised when the suite claims coverage without naming the source root, or
when a tracked product surface is outside the declared measurement without an explicit reason.
`pf-no-floor` is raised when a measured root has no floor or ratchet record.

The floor is a coverage ratchet: a successful gate may raise it to the measured value, and the
contract sets no universal percentage.

### 2. All declared layers run

The gate collects every layer declared by the target and reports a declared layer that has no
collected tests. Conditional layers are omitted with a not-applicable record.

`pf-empty-layer` belongs to the layer contract, and this gate consumes its result.

### 3. Continue past the first failure

The default proof run collects all declared failures needed to repair the suite in one pass. A
first-failure mode may exist as a developer convenience, but it is not the repository gate unless
the target records why it is equivalent to full evidence.

`pf-stop-first` is raised when the authoritative gate uses `--maxfail=1`, an equivalent stop-first
setting, or a wrapper that discards failures after the first one.

### 4. Prove order independence

The suite runs with randomized or otherwise declared test ordering and records the result. The
order check is repeatable and its seed or equivalent is observable in CI output.

`pf-order-unproven` is raised when no CI definition that runs the gate carries a randomizing flag
and `proof.orderProof` declares nothing. Where the flag cannot be read (a runner without one, or one
set inside the runner's own configuration), the owner declares in that key, in a sentence, how order
is proven and where its seed or equivalent is observable. The verifier takes the sentence as given.

### 5. Carry the gate into CI and the active interface

CI invokes the same proof command and preserves the measured roots, layers, floor and order
settings. When the repository declares an operations front, every active entry point that is part
of the presented interface has a test or a recorded not-applicable reason.

The gate invocation is a CI line that runs the declared `cost.scopes.ci` command or a known test
runner of the project's language: in a `pytest` or `unittest` project another language's runner or
order flag is noted and never counts. `pf-no-ci` is raised when the repository holds no CI
definition. With definitions and no recognised line, the doctor's `conditional` says `undetermined`:
declaring `cost.scopes.ci` with the command CI runs settles it. `pf-untested-entrypoint` is
conditional: it is raised only when an operations front is declared and an active entry point has
neither a test nor an explicit not-applicable record. Without an operations front, the code does not
apply.

### 6. The gate is cheap without being narrower

A run costs what it writes and what it runs. The gate declares where its temporary files live, how
many workers it takes, the git configuration it inherits, and the scope of each tier: a task runs a
targeted proof — the file or directory it touched; a close runs the diff's selection inside the
whole gate; and CI and the release run everything. A narrower local scope is the same gate run on less, and the merge still waits for CI: the full run or, under an integration branch, that branch's PR check.

Those four facts are a declaration because this front grades structure:
`proof.cost` in `.agents/quenching.json` names the temp root (`isolated` or `system`), the worker
count (`auto` or a positive integer) and the `task`, `close` and `ci` commands. A malformed
declaration is a `pf-config-invalid` refusal.

`pf-cost-undeclared` is raised when a target that declares layers leaves the contract whole or in
part undeclared, and, with no layer declared, when `shared.ci.enforce` lets a merge rest on the
local gate and `scopes.ci` is missing; the message names the missing keys and, for `scopes.ci`, the
command the CI already runs. `pf-temp-shared` is raised when the declared
temp root is `system`, `pf-scope-wide` when the close scope is the CI scope, and `pf-task-wide` when
the task scope is the close scope or has no slot for the target: `<word>` or `{word}`, one name with no
space or comma inside and no `$` before it, as in `npm test -- <path>`. A fixed command can only be the
whole suite or a selection by diff. All four are judgement: moving a temp root, choosing a scope,
narrowing a task and bounding workers are changes to the target's own runner.

`cq proof run <task|close|ci>` runs a declared scope with no shell and, for `close` and `ci`, leaves
the record a merge with no CI needs. `cost.rerun`, optional, is the command it names after a red run
to repeat only what failed. The align offers both and runs neither.

## Projects that do not use pytest

`runner` in the inventory is `pytest`, `unittest` or `other` (another language). A check that does
not apply to the runner is named once under `conditional` as `not-applicable` and raises no finding.

## The closing check

Every run answers one question, with findings or without: **does a PR check into the integration
branch (the primary, without one) run the declared close scope or the whole suite, and does the
target name it as the closing check?** It raises no `pf-*` code, because the answer depends on what
a job runs and on branch policies. What a named check then does is owned by
`quenching-specs` `specs-conclude/step-7-gate.md` §The CI as the closing gate.

`git_read(verb="base")` gives the branch. The evidence depends on the provider:

- **GitHub:** the workflow's `pull_request` trigger with its branch and path filters, and what its
  jobs call, following a reusable workflow.
- **Azure:** the `ci` check of `git_read(verb="preflight")`, which reads the build policy of the
  integration branch, then what that pipeline runs. A `ci` check with no `buildPolicy` field read no
  policy: that is `undetermined`, not "no check".
- **GitLab:** the pipeline file's merge request rules. Add that `git_read(verb="pr_checks")` has no GitLab
  reader, so `conclude` step 7 would still run the local gate.

The name that counts is the one step 7 reads, the check as the PR shows it: on GitHub the job, often
a last job that sums the others; on Azure the build policy's display name, where `Build` names no
pipeline.

| Answer | Report |
| --- | --- |
| a check runs it and `AGENTS.md` names it | the name and the evidence; nothing to do |
| a check runs it and `AGENTS.md` does not name it | the name, the evidence and the line to add to `AGENTS.md`: ``Closing a spec: the `<check>` check on the PR head is the gate (it runs on the head merged into `<base>`).`` With it, the merge waits for the check |
| no PR check runs it, or the branch has none | say so, and the consequence: the local gate is the only proof before the merge |
| `AGENTS.md` says the local gate closes the specs | the owner declined; suggest nothing |
| the evidence does not settle it | `undetermined`, with what is missing |

Report every `undetermined` entry of the doctor's `conditional` beside this answer, so a clean probe
does not read as a gate that was seen.

The align edits neither `AGENTS.md` nor the CI: the owner decides.

## The batch run

A second question of the same kind, also with findings or without and with no `pf-*` code: **when
did the full suite last end green on the integration branch (the primary, without one)?** Specs
merge there on less than the whole suite, so only a run of the `ci` scope on that branch, nightly or
after a number of merges, finds what the selection missed.

The evidence is the trigger in the CI file that runs that scope on that branch (a schedule, or a
push or merge trigger), and then the last runs, read from the provider with the tool the session
already has. A schedule in a file proves no run: a schedule can be disabled, and on GitHub it runs
on the default branch only.

- **GitHub:** `gh api repos/{owner}/{repo}/actions/workflows/<file> --jq '.state, .updated_at'` (a
  state other than `active` is disabled, since that date), then `gh run list --workflow <file>
  --branch <branch> --limit 20 --json event,conclusion,createdAt,headSha`.
- **Azure:** `az pipelines show --name <pipeline> --query queueStatus` and `az pipelines runs list
  --branch <branch> --pipeline-ids <id> --top 20`.
- **GitLab:** the schedule lives in the provider: `glab schedule list` and `glab ci list --ref
  <branch>`.

| Answer | Report |
| --- | --- |
| green in the last 3 days, or nothing merged since the last green | its date and commit; nothing to do |
| it runs, and the last green is older or there is none | the date of the last green and how the runs since ended |
| it is disabled | that it is disabled, since when, and the last green run |
| no full run reaches the branch | say so: a regression the selection missed waits for the release |
| no access to the provider, or no tool for it | `not measured`, and the command to run |

The align reports and changes nothing: no CI file, no schedule state and no grant.

### When the batch turns red

Where a full run reaches the branch, ask the owner once: **when it ends red, who finds out, and
where?** A red run nobody reads finds nothing. A notification step in the CI file does not answer
it, so never guess it from there; an answer `AGENTS.md` already records is not asked again. With no
answer, report it as not known. One queue somebody reads is enough: an issue or work item that the
failing run opens and the next green run closes. The CI change is the owner's.

## The shipped standard

A third question, with findings or without and with no `pf-*` code: when the target has a
`docs/standards/ci-cd/test-cost.md`, does it lack a section of the shipped one
(`.agents/quenching/assets/knowledge/standards/ci-cd/test-cost.md`)? Compare the headings by subject,
not by exact words: a translated or renamed section is there. Name the missing ones and ask once; on
a yes, add those sections in the copy's language, leaving what the owner wrote as it is. No copy, or
no shipped file in this install, is nothing to report.

## Finding codes

The gate contract defines these codes:

| Code | Meaning | Severity | Band |
| --- | --- | --- | --- |
| `pf-unmeasured-surface` | A claimed product surface is outside the declared measurement without a reason. | `error` | judgement |
| `pf-no-floor` | A measured source root has no coverage floor or ratchet record. | `error` | structural |
| `pf-stop-first` | The authoritative gate stops after the first failure. | `error` | structural |
| `pf-order-unproven` | Test order independence has not been exercised with observable evidence. | `error` | structural* |
| `pf-no-ci` | The repository holds no CI definition. | `error` | judgement |
| `pf-untested-entrypoint` | An active operations entry point lacks test or not-applicable evidence. | `error` | judgement |
| `pf-cost-undeclared` | A target that declares layers leaves the cost contract whole or in part undeclared, or a merge may rest on a local gate with no declared `scopes.ci`. | `error` | judgement |
| `pf-temp-shared` | The declared temp root is the machine's directory, so each run writes the disk. | `error` | judgement |
| `pf-scope-wide` | The close scope equals the CI scope, so every local run pays the whole suite. | `error` | judgement |
| `pf-task-wide` | The task scope equals the close scope or has no slot for the target, so every task pays more than what it touched. | `error` | judgement |
| `pf-coverage-missing` | `proof_write(verb="ratchet")` found no coverage artifact; the target's gate has not produced one. | refusal (exit 2) | refusal |
| `pf-coverage-invalid` | The coverage artifact exists but cannot be read, or is a binary `.coverage` with branch data; `coverage json` is the way out there. | refusal (exit 2) | refusal |
| `pf-coverage-no-measured-root` | The coverage artifact measures none of the declared measured roots. | refusal (exit 2) | refusal |
| `pf-floor-invalid` | The floor file is malformed, or a floor in it is not a finite number. | refusal (exit 2) | refusal |
| `pf-readme-invalid` | The proof README cannot be read as UTF-8 or holds two generated zones; `readme` refuses it (exit 2) and the doctor reports it. | `error` | judgement |
| `pf-floor-regressed` | A measured root's coverage fell below its recorded floor. | `error` | judgement |
| `pf-floor-unmeasured` | A root has a recorded floor but the coverage artifact did not measure it. | `error` | judgement |

`pf-floor-regressed` and `pf-floor-unmeasured` go to the human: lowering a floor or dropping a root
is the owner's decision. The four refusals stop the ratchet before it compares anything;
the closing command is the target's own gate producing a valid artifact or the owner fixing the floor
file. Either blocking finding or any refusal leaves the floor file unwritten, so `--raise` raised nothing.

`pf-untested-entrypoint` applies where the operations-front declaration establishes it, and the
not-applicable record stays visible to the proof README and gate report.

The `pf-order-unproven` band is conditional: `bands.md` makes it structural only when an existing
gate can take a bounded, non-blocking order experiment; otherwise it is judgement and the align
reports the target-owned CI change that would close it. The same file resolves the no-layers-declared rule.

<!-- rationale -->

The gate rules keep a coverage number attached to the code and execution context that produced it.
CI and active-entry-point checks close the local-machine boundary and are conditional where the
target has no such interface. A gate nobody can afford to run stops being evidence, so what a run
writes, how many workers it takes and how wide each tier is are declared, rendered into the
generated README, and reported as judgement, because the runner belongs to the target.
