# Handoff: autopilot of 2026-12-26, round 5 open

## Handoff Confidence
High: the state below was read from git, GitHub and the spec store at the stop.

## Objective
The owner asked: "Realize o deploy do quenching a partir da branch de develop atualizada, aplique o align completo de forma autonoma, e siga com autopilot (sem teto e até secar)". Deploy and align are done. The autopilot goes on until the queue is dry: `--until-dry`, no launch ceiling, at most 3 workers.

## Last Request
"Pare os trabalhos para continuarmos em outra sessao com autopilot"

Status: Answered

## Current Status
**Working:** `main` is 1c05ae08. Production runs 0.4.0 (tag `v0.4.0`, commit 84614b1b, deployed by ANOTHER session of the owner), all 8 containers up at 18:06, Valkey 9.2.2. Its gate passed: 13 pillars. That session also ran `release-desktop.sh` for 0.13.0 and builds spec 902 in slot 4: neither is this run's; do not touch them.

**Broken:** nothing known on main from this run. No container, process, stash or uncommitted file of this run is left.

## Decisions
- The invocation authorizes forced execution, push, PR and merge after a verifier PASS and green CI. A production deploy, a release, a new grant and whatever widens what CI, hooks or scripts execute are the owner's: human epic 825.
- This machine IS the production host (192.168.15.199). Only the `eclume-test` compose, one session at a time (903), taken down with `down -v`. Never touch `eclume-*` production containers or another project's.
- Python: `uvx --from 'uv>=0.11.25,<0.12' uv run ...`; `remote-run` does not exist here. pytest always with paths. Rust only in CI.
- 899: a job green in attempt 1 and skipped in attempt 2 of a run that succeeded counts as proved. Accepted, in the Design of 901.
- 170 stays open; the `.quenching-version` pin (12.0.0) and 4 delivery findings are the owner's, in 825.
- The MCP server of an old session predates the deployed layer: use the CLI `cq`. A new session may have the current one.

## Completed Work
- quenching d4a017c4 deployed and aligned: spec 896, PR 856.
- Merged and archived: 881 (857), 897 (858), 440 (859), 900 (860), 899 (862), 869 (863), 894 (865), 904 (866). Epics 889 and 901 closed, each with its one review done.
- Of these, only 881, 897, 440, 900 and the align are in release 0.4.0; 899, 869, 894 and 904 are not.
- Closed with evidence: 849, 865, 883, 166, 319, 898. 654 went into 440.

## Open Work
- **895** (last of epic 858): built and pushed, PR https://github.com/holetz/eclume/pull/867, head 543ce94e, slot 1, 2/2 tasks. CI job `python` was still pending. Not verified, not merged. Its runner's build reservation expires 2026-12-26T21:45:30Z (18:45 -03).
- New specs without an epic, for the next round: 903 (nothing enforces one `eclume-test` session at a time), 905 (the deploy plan misses a Valkey 9.2 started by a deploy that stopped halfway), 906 (500 on numbers and U+0000 in writes and searches). 906 comes after 895. Also seen: `NOTICE.md:170` still says Valkey 9.1.3, the compose files use 9.2.2.
- Epic 858 lacks 895, its one correctness and security review, and its Outcome.

## Validation Evidence
- 869: 1247 edit x deletion steps on a real Postgres, no 500, no deadlock.
- 894 merged with 869: 413 passed; with the server's Redis limit removed, 3 failed as they should.
- 895: the worker reports 18 of 37 new tests failing on main and all passing on the branch. The conductor has not read the diff.
- NOT run: a host gate on any commit after 84614b1b.

## Blockers
None for 895. The host gate now shares the GPU and memory with a production that is up: read `docs/project/host-setup.md` (pillar `gpu-e2e`, from line 319) before starting it.

## Next Actions
1. Read `.quenching/autopilot/2026-12-26/rounds.md` (only on this machine): round 5 is open; resume it with `/quenching-specs autopilot --until-dry`, no launch ceiling.
2. 895: check the CI of PR 867, read the diff, launch a `quenching-spec-verifier`. Look hardest at: a cursor the server issued is never refused (names with unusual valid text, limits of the column); the date cursor followed by U+0000, now 422; the MCP search, which now refuses a bad offset; the contract 2.42.3 being text only. PASS: `cq git pr merge --url ... --spec 895`, `cq specs reconcile --write`, fast-forward `main`.
3. One `quenching-spec-reviewer` for 858: the merges on main after 2f20ef45 that belong to its members, except 879's, already reviewed. Epics 889 and 901 were reviewed. Reproduced findings become specs of the next round.
4. Host gate on the final main: `bash deploy/gate.sh --background <sha>`, read with `--status`. Never in the foreground (over 10 min). It is the first of this run on the ports of 897.
5. Close 858 with `## Outcome`, audit (git status, stash, worktrees, claims, processes), close round 5.
6. Next round: 903, 905, 906 and the queue's triage; map if fewer than 3 specs; until dry. 905 only makes the plan print more; anything that changes what a deploy does goes to 825.
7. Final report to the owner in Portuguese, with:
   - do not `--rollback` to a version older than Valkey 9.2 (893, 905);
   - 885's push path was tested with stubs only; the exact case of 899 was never seen in a real run;
   - voice samples left before 882 were not counted in production (892); a `started_at` stored as `infinity` breaks `GET /recordings`, not checked in production;
   - open PRs: 783 (775) and Dependabot 788, 801, 822, 851;
   - awaiting their word: a session in the quenching repository for its defects 456, 641, 770, 781, 784, 880 and half of 779 (770 and 784 first);
   - `.quenching/bootstrap/bootstrap.sh --check` proposes replacing `~/.local/bin/cq` and adding `external_directory` permissions to the opencode config: not applied, never told to the owner.

A background command with an explicit timeout is killed at 10 minutes by the tool: start long ones with `setsid nohup` and leave the timeout out.

## Facts
- branch: main (1c05ae08); spec: null in the facts, epic 858 by the conversation
- files modified: none uncommitted
- commits of the run: 5f08e7dd..1c05ae08 on main, plus db5d3c3 and 543ce94e on `plan/895-forged-cursor`
