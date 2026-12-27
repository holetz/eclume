# Delivery finding disposition bands

<!-- rules -->

Delivery finding codes, their disposition bands and the pipeline-specific closure shapes. The common axis is defined in
[`front-align/mold.md`](.agents/quenching/references/front-align/mold.md) §Disposition bands.

## Structural findings

Structural findings describe a pipeline relationship that is statically decidable and has a
bounded shape repair. They do not authorize a deployment or a release.

| Code | Closure |
| --- | --- |
| `delivery-trigger-unreachable` | Connect the declared trigger to an intended job or stage, then rerun the verifier. |
| `delivery-stage-unreachable` | Repair the stage dependency or remove the stale declared stage under the target owner's review, then rerun the verifier. |
| `delivery-checkout-missing` | Add the checkout provenance required by the job's commands, then rerun the verifier. |
| `delivery-setup-missing` | Add the declared runtime or dependency setup required by the job, then rerun the verifier. |
| `delivery-runtime-drift` | Align the workflow runtime with the toolchain declaration, or hand the version choice to the toolchain owner when none is declared. |
| `delivery-release-unreachable` | Repair the release path's reachability from the pipeline without choosing its promotion policy, then rerun the verifier. |

## Judgement findings

The delivery align reports each judgement finding with its evidence and the owner action that can
close it; the owner runs that action.

| Code | Evidence to report | Closing decision to name |
| --- | --- | --- |
| `delivery-provider-policy` | Provider or provider-equivalent syntax and the unsupported or ambiguous choice | The target owner's provider decision, then the corresponding delivery alignment. |
| `delivery-environment-policy` | Environment names, gates or promotion targets whose intended policy is not statically inferable | The target owner's environment and promotion decision. |
| `delivery-publish-scope` | Release or publish path and the scope it would expose | The target owner's reviewed release and publication decision. |
| `delivery-permission-policy` | Workflow or job permissions above `read`/`none` (`write`, `write-all`, or a level static reading cannot prove read-only); a block of only `read`, `none`, `read-all` or `{}` is not a finding | The read-only security audit and the target owner's reviewed permission change. |
| `delivery-run-not-cancelled` | The workflow a new commit on a pull request runs again, and the jobs no cancellation covers | The target owner's reviewed workflow change, from §Remedies to paste. |
| `delivery-no-time-limit` | The jobs with no limit, or with the longest one | The same, with a limit above the job's usual duration. |
| `delivery-sum-job-skippable` | The summing job and the jobs it needs | The same. Whether its check is required is not in the file: ask, or leave it unsaid. |

Permission observations go to the security pillar.

## Remedies to paste

Report the block of each finding with its workflow. The owner pastes it: a change to a workflow is a
decision of its own, and the align makes none. What the file cannot say (an expression, a `types`
list without `synchronize`, a called workflow) raises no finding.

`delivery-run-not-cancelled`, GitHub Actions, at the top of the workflow. Only runs of the same pull
request share a group, so a push that releases or deploys is neither cancelled nor replaced:

```yaml
concurrency:
  group: ${{ github.workflow }}-${{ github.event.pull_request.number || github.run_id }}
  cancel-in-progress: true
```

Where the workflow or the job already has a `concurrency:` block, change that block and add no second
one, which is not valid YAML. Set
`cancel-in-progress: ${{ startsWith(github.event_name, 'pull_request') }}` in it. Its `group` must
differ from one pull request to another, or one cancels another's run; a group kept shared on purpose,
to run one deploy at a time, stays as it is, and the pull request jobs move out of it.

Azure Pipelines, for a GitHub or Bitbucket repository: this line inside the `pr:` block the file
already has, the rest of the block unchanged (cancelling is the default):

```yaml
pr:
  autoCancel: true
```

`delivery-no-time-limit`, on each job named. GitHub Actions stops a job at 360 minutes by default;
Azure Pipelines at 60, so only `timeoutInMinutes: 0` is reported there.

```yaml
    timeout-minutes: 30    # GitHub Actions
```

```yaml
  timeoutInMinutes: 30     # Azure Pipelines
```

`delivery-sum-job-skippable`, GitHub Actions only: in Azure Pipelines a failed job fails the whole
run. Keep the job's name, the one the ruleset requires, and list every part in `needs`:

```yaml
  all-checks:
    needs: [part-a, part-b]
    if: always()
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@v7
      - if: contains(needs.*.result, 'failure') || contains(needs.*.result, 'cancelled') || contains(needs.*.result, 'skipped')
        run: exit 1
```

A part that is skipped on purpose comes out of the `skipped` term.

## Non-finding states

An absent delivery signal is **not applicable**, not a finding. A present but unreadable or
contradictory workflow declaration is a refusal that preserves the exact provider error. A
readable tree with no finding is conformant. Unsupported provider syntax is **not measured** until
an adapter or an evidence-backed equivalent is available.

## The complete mapping

Each delivery finding has one and only one disposition; delivery has no mechanical finding today:

| Band | Codes |
| --- | --- |
| Structural | `delivery-trigger-unreachable`, `delivery-stage-unreachable`, `delivery-checkout-missing`, `delivery-setup-missing`, `delivery-runtime-drift`, `delivery-release-unreachable` |
| Judgement | `delivery-provider-policy`, `delivery-environment-policy`, `delivery-publish-scope`, `delivery-permission-policy`, `delivery-run-not-cancelled`, `delivery-no-time-limit`, `delivery-sum-job-skippable` |


