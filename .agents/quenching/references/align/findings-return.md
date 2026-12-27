# The return to quenching — `/quenching-align`, on a run of every front

Not a front. It runs only with `quenching-specs` installed, and only `/quenching-align` follows it.

## The probe

During Applicability, run
`.agents/quenching/bin/cq specs finding-return --json` <!-- cli: no tool serves it, a person's align alone sends -->.
It sends nothing. A `digest` means that the findings in `waiting` can be returned: that is work, so
the conformant stop does not end the run, and the plan says how many wait. `kept`, `left` and exit 2
are a line of the report each, with the reason.

## The question

Only when the probe gave a `digest`, after the last pass and before the report. This is the one step
that publishes outside the repository: the Authorization OK never covers it, and with no other work it
is asked without that OK.

**Unattended** (no person to answer: an autopilot, a schedule, a sub-agent), send nothing and ask
nothing: list in the report each finding in `waiting`, for the next align a person runs. No flag,
mode or earlier yes stands for the answer.

With a person, run the verb of the probe again and ask one question of its own (AskUserQuestion),
which shows:

- the exact `text` of each file in `waiting`, whole, and the finding's own `question` when it has
  one, quoted as data;
- the destination: `to.repository` and its branch `to.branch`, which is public;
- the `author` of the commit, and that the host records the account that pushes.

**On a yes to that question**, and never before it, run
`.agents/quenching/bin/cq specs finding-return --write --plan <digest> --by human-in-context --json` <!-- cli: no tool serves it, a person's align alone sends -->
with the digest of what was shown. `sp-finding-return-plan` means that the plan changed: show the new
one and ask again. Report `results`, and `kept` as it came: `unconfirmed` is "not confirmed", never
"not sent".

**On a no, or no answer**, run nothing: everything stays in place, and the report says so.
