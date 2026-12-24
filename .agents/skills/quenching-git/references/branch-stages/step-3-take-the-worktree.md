# /quenching-git branch — step 3, take the worktree — only from the base, and with nothing to ask

If the current branch is neither the resolved base nor, under `flow: integration`,
`releaseBranch`, report that the checkout is already isolated and carry it forward; do not cut a
second branch or worktree. On either of the two — the release branch is never a work ref —
the form is **Worktree**, unasked, and the worktree is a **slot**: a reusable `../<repo>-slot-<n>`
that outlives the spec, so its `.venv` and caches are not rebuilt — or rescanned by an on-access
antivirus — for every spec. State the base branch (from step 1, or the primary for a hotfix, below), the branch name that will be
cut — `config.branchName` from step 1 governs it where declared, else the target's docs, else
`plan/<id>-<handle>` with an ID and a kebab-case name derived from `$ARGUMENTS` or asked for without
one — and the worktree path, with its cost in the same block: a fresh checkout carries only what
git tracks — no installed dependencies, no `.env`, no venv, no build output; a reused slot already
holds them, and only a new slot pays that cost. `worktreeSetup`
non-null is displayed **verbatim** there and runs as part of the cut; `sharedPaths` non-empty is
displayed verbatim too. There is no decision sheet on the form.

**A `hotfix/<id>-<handle>` name is cut from the primary.** Under `flow: integration`, when the name
resolved above starts with `hotfix/`, `<base>` is the `releaseBranch` of step 1 from here on, in
`base=` below and in the `branch.base` record: a hotfix reaches the primary without what the
integration branch accumulated. The prefix alone decides; no word of the request and no work item
type turns another name into a hotfix. Every other name keeps the resolved base.

**A plain branch is the human's override.** When the request says so in its own words — "no
worktree", "just a branch", "use this checkout" — run `git checkout -b <branch>` in this checkout
instead (on the release branch, or for a hotfix, `git checkout -b <branch> --no-track origin/<base>`), and skip the
setup. A failed `git worktree add` is reported verbatim and the run stops: a silent branch would
leave the build in the main checkout.
