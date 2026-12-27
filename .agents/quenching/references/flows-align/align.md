---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), Read, Grep, Glob, Bash(python3:*), AskUserQuestion, Write, Edit
---

# /quenching-align flows — the git, release and specs flows

**Input**: `$ARGUMENTS` (an optional target repository root; omit to use the current repository).

Compares how the target branches, checks, releases and tracks work with what quenching recommends.
It owns no tree and no `cq` route: every row of §The checks reads a verb that already answers, and
the only file it writes on its own is `.agents/quenching.json`. The common front contract is in
[front-align/mold.md](.agents/quenching/references/front-align/mold.md).

Resolve `cq` per
[tool-resolution.md](.agents/quenching/references/align/tool-resolution.md)
§Resolving the tool. Set `TARGET_ROOT` to the supplied argument, or to `.` when omitted, and pass it
to every call as `root`. Branch on JSON and exit code, never on prose.

**Applies** to a repository with a git remote. With none it is `not applicable`, and
`git-preflight-remote-unknown` says so. A declared `shared.profiles.installed` keeps this front in
when it names `flows`, `specs` or `git`: a list made before the front existed never hides it.

## Under the conductor

It runs last. The conductor runs §The probe before the plan, so the plan shows the "Run" block,
which goes ahead on the run's OK, and the "Own" block, each item asked by itself when this front's
turn comes. Re-read `config_read(verb="check")` then: an earlier front may have changed the file.

## The probe

Independent reads; run them together. Take `config_read(verb="check")` from the conductor when it
already ran it: it is the conductor's first probe, because it may seed the file.

```text
git_read(verb="preflight", root="$TARGET_ROOT")
git_read(verb="release_status", root="$TARGET_ROOT")
git_read(verb="release_proof", root="$TARGET_ROOT")
git_read(verb="conventions", root="$TARGET_ROOT")
config_read(verb="check", root="$TARGET_ROOT")
specs_read(verb="doctor", root="$TARGET_ROOT")
```

and, in the target, `cq git hooks --json` <!-- cli: no MCP tool for git hooks --> without `--write`.

## The checks

"Run" is the one OK of the align. "Own" is a yes of its own, asked per item and never covered by it.

| Code | Finding when | Remedy | OK |
| --- | --- | --- | --- |
| `flow-push` | preflight `push` is `fail` | what its `reason` names: credentials or a read-only remote | own |
| `flow-store` | preflight `store` is `fail` | create or push the store branch, as the message says | own |
| `flow-host-auth` | preflight `ghAuth` is `fail` | the person signs in | own |
| `flow-ci-idle` | preflight `ci` is `unavailable` | the owner fixes the runner or the billing | own |
| `flow-checks-optional` | a branch of `ci.requiredChecks` (GitHub) is `absent`, or `ci.buildPolicy` (Azure DevOps) is neither `present` nor `unreadable` | require the check in the host's branch rules | own |
| `flow-gate-unnamed` | a check is required on the base and `AGENTS.md` names none of them | one line in `AGENTS.md` naming the PR check that runs the repository's gate, so a spec may close on it | own |
| `flow-release-config` | `release_status` has `findings`, or exits 2 over the configuration | the key the finding names | run |
| `flow-release-stuck` | `release_status` shows `unpushed`, `pending`, `undone` or `undoneDoubtful` in a `signal` | `/quenching-git release` | own |
| `flow-proof-repeated` | `release_proof` has `repeated` | §A repeated proof | own |
| `flow-guard-off` | `shared.git.worktreeGuard` or `shared.git.protectBranches` is not `true` in `.agents/quenching.json` | `config_write(verb="set", key=<key>, value="true", layer="project")` | own, per key |
| `flow-githooks-inactive` | `cq git hooks` would write, or refuses over a foreign path whose hooks do not call the shipped ones | `cq git hooks --write`, or the `remedy` it prints | own |
| `flow-conventions-unread` | `conventions` has `configUnknown`, `configBad` or `namingRefusedBy` | correct the key it names | run |
| `flow-key-dead` | `config check` has `unknown` or `malformed` | §A key nothing reads | own or run |
| the `sp-*` code itself | `doctor` has `findings` | the finding's own `remedy` | run for a configuration key; own for a spec, a type in use or a card |

**What a read could not answer is no finding and no conformance.** `unknown`, `unreadable`, `skipped`
and a failed call are **not answered**: report each with the host's reason. Never fill one in from
the workflow files or from another check.

- `git-hooks-path-foreign`: read `commit-msg`, `pre-commit` and `pre-push` in that path. Each calls
  the shipped script → conformant. `git-hooks-not-deployed` is not applicable.
- `release_proof` exit 1 is no finding by itself: only `repeated` is. `not-proved` and `unknown`
  are reported with their `reasons`.
- A release with `next` pending and nothing in the signals above is work in progress, not a finding.

### A key nothing reads

- `near` has the key → it is a **typo or a misplaced key**: somebody meant that setting, and today
  the default applies. Never propose removing it. Show the old name, the new name and the value, and
  what changes when it starts to apply; on its own yes, set the new key and unset the old one. The
  new name already declared → show both values and let the person choose.
- No `near` → show the value and propose
  `cq config unset <key> --layer project` <!-- cli: no MCP tool for config unset -->, under the run's OK.
- `malformed` → the person gives the right value; it takes its own yes.

### A repeated proof

The same workflow ended green more than once on the same content, usually on the PR and again on the
push of its merge. Show each run with its event and minutes, and the two ways out; the workflow is
the target's, and this front never edits it:

- **Drop the push trigger** of that branch. The PR is the proof; a direct push is then judged by nobody,
  so it needs the branch closed to direct pushes.
- **Keep it and skip the heavy jobs** when the PR already judged the same tree. Every push still
  leaves a run, at the price of a condition to maintain.

Say that a cache, a deploy or a publication hanging on the push run would stop with the first.

## Workflow

### 1. Probe

Run §The probe, then read `AGENTS.md` and the two guard keys. Nothing found → report "flows
conformant, nothing to align" with every **not answered** row, and stop.

**Done when:** each row of §The checks is a finding, conformant, not applicable or not answered.

### 2. Plan and apply

List the findings in two blocks: those under the run's OK, and those that take their own, each with
its evidence and remedy. Under the conductor the first block runs on the inherited OK; run
directly, it takes one OK. Then ask the second block item by item, each as its own question.
A decline leaves the item in the report.

Write only `.agents/quenching.json`, the `AGENTS.md` line and this clone's `core.hooksPath`. A
branch rule, a workflow, a credential, a runner, a card and a release belong to the person or to the
command named in the row.

**Done when:** every item was applied, declined or handed over.

### 3. Verify and report

Re-run only the reads whose rows changed. Report by code: evidence, what was applied, what was
declined, what waits for the person, and what was not answered and why.

**Done when:** no row is presented as healthy without an answer behind it.

## Invariants

- A key close to a known name is renamed or left; it is never removed.
- No workflow, branch rule, hook body, permission or `allowed-tools` line is edited here.
