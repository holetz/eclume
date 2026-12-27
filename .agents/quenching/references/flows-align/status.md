---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), Read, Grep, Glob, Bash(python3:*)
---

# /quenching-align status flows — read the git, release and specs flows

The read-only view of the front. Read
[flows-align/align.md](.agents/quenching/references/flows-align/align.md) §The probe §The checks: they
are the one list of reads and codes.

## Workflow

### 1. Read

Run §The probe with `TARGET_ROOT` set to `$ARGUMENTS`, or `.` when omitted. Without a git remote the
front is `not applicable`: say so and stop.

**Done when:** every read answered, or its refusal is kept as returned.

### 2. Report

One table, one row per code of §The checks: state (finding, conformant, not applicable, not
answered), evidence and remedy. A finding names `/quenching-align flows`, or the person or command
its row names. For `flow-proof-repeated` give the minutes of each run; for `flow-key-dead`, the
`near` name when there is one.

**Done when:** no unanswered read is shown as healthy.

### 3. Hand back control

State that nothing was written.

**Done when:** the report states its read-only boundary.
