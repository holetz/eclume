# Autopilot of 2026-12-25: go on from another machine

## Handoff Confidence
High for what is merged and for the queue; Medium for 869: its code was saved in the middle of the work and no suite was seen green on it.

## Objective
Run the quenching-specs autopilot on eclume as conductor until the queue is dry, publishing each spec after a verifier PASS, with the host for builds.

## Last Request
"Pare os trabalhos para seguirmos em outra maquina"

Status: Answered: every agent and suite of this run is stopped and the state is pushed.

The request that opened the run, still in force: "Autopiloto, sem teto, até secar. Usar o host em 192.168.15.199 para builds e afins". Read as `--until-dry`, no launch ceiling, 3 workers at most; push, PR and merge authorized after a PASS and green CI. The user is answered in Portuguese, with short reports.

## Current Status
**Working:** `origin/main` is at d8ba7012 (866, PR #855). Merged and archived in this run: 786, 796, 798, 778, 788, 810, 809, 872, 885, 882, 884, 887 (reduced), 863, 866.
**Broken or unknown:** 869 is half built. The host gate was never finished on a `main` of this run: `eclume/gate` on ddc6d601 is `pending` because the call was cut during `gpu-e2e`.

## Decisions
They are in `## Design` of 858, 889 and 825; read them before acting. The ones that are easy to undo by mistake:
- 887 failed three times as a pasted procedure. Only the text of the plan was merged; the rest is 893, for the owner. Do not write that runbook again.
- `contracts/openapi-v1.yaml` is contract text: the audit's "pipeline not ruled out" is accepted for 866, 869 and 894, for that file only.
- Epic 841 (826-840) and the members of 507 and 644 stay with the owner.
- Not authorized without the owner: deploy, release, a new database grant, widening what CI, hooks or scripts execute.

## Open Work
- **869**, branch `plan/869-edit-while-deleted`, last commit marked WIP, no PR. 0 of 3 tasks checked. Its Design and Tasks are approved and in the store. A full `server/tests` run was in progress on the host and was killed: its result is unknown.
- **894** (a sign-in test that fails when selected alone) and **895** (forged number or name cursors, to be reproduced first): captured, members of 858.
- **881** (test ports outside the ephemeral range): member of 889, waited for 858 because both use the `eclume-test` ports.
- Epics 858 and 889 are open; neither had its closing review.

## Validation Evidence
- 863 at 0fc8bf57: 79 tests passed on the host; 866 at 880a6aa9: all probes passed on the host; both with a verifier PASS and green CI.
- 869: nothing proved. The commit was made to save the work, not because a check passed.
- `eclume-test` was taken down on the host at the stop, and no suite of eclume was left running there.

## Blockers
None for 869, 894, 895 and 881. The owner's decisions are in 825 and block only their own specs: 766, 779, 802, 814, 815, 822, 823, 842, 844, 849, 852, 859, 873, 877, 892, 893.

## Next Actions
1. On the new machine: `git fetch origin`, `cq specs pull` if the store needs it, and read `## Design` of 858 and of 869. Check that `ssh` to the host, `remote-run`, `gh` and the Docker context of the gate (`git config eclume.gateContext`) work there; `git config core.hooksPath .githooks`.
2. Relaunch a `quenching-spec-runner` on opus for 869 in a worktree on `plan/869-edit-while-deleted`. It reviews the WIP commit against the Design, runs `test_deleted_meanwhile.py`, `test_writer_pairs.py` and the whole `server/tests` on the host, then checks the tasks and concludes. The probes of the conductor are the artifacts `probe-869-test.py` and `probe-869-run.sh` of 869: 33 edits against the deletion of the object, the recording and the account, in both orders, to run before the verifier.
3. After the merge of 869: 894 and 895, one at a time, with a fresh orchestrator or runner. Then 881.
4. One `quenching-spec-reviewer` on opus for 858 (merges after 2f20ef45, except those of 879, already reviewed), then one for 889. Reproduced findings become specs.
5. `bash deploy/gate.sh --background <final main sha>`, read it with `--status` (never a foreground call: it takes more than 10 minutes).
6. Close 858 and 889 with `## Outcome`, note 880 and 883 (defects of the quenching tool) in 825, triage again, and give the final report.

For the final report: do not use `--rollback` to a version older than Valkey 9.2, `deploy.sh` does not refuse it yet (893); 885's path on a push to `main` was tested with stubs only; samples of voice left before 882 in production were not counted (892); a `started_at` stored as Postgres `infinity` breaks `GET /recordings`, possible only before 809, not checked in production; PR #783 (775) and the Dependabot PRs 787, 801, 822 and 851 are open.

The record of the rounds is the artifact `autopilot-2026-12-25-rounds.md` of 858. Worktrees and slots are local to the first machine: slots 1, 3, 4, 6, 7 and `eclume-wt-290` there hold other work, all of it clean.
