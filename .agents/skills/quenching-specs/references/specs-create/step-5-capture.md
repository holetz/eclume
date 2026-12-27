# /quenching-specs create — step 5, capture

Resolve the tool per
[align/tool-resolution.md](.agents/quenching/references/align/tool-resolution.md)
§Resolving the tool; branch on the **exit code** (0 ok · 1 findings · 2 refusal), never on prose.

Write `## Problem` — the problem or opportunity in the source's own framing, two sentences on the
sentence path.

**Plan-source path:** additionally write every section the plan actually supports, its own
entry of `sections` in the same call. Where the plan was
silent on a section you are writing others around, write `- none — <what the source did not
record>`. Never fabricate.

Each spec is **one** `specs_write(verb="create")` with everything above; then the closing `validate`:

```text
specs_write(verb="create", name="<title>", subject=<key>, type=<key>, level=<"epic", only for an epic>,
             tags="<subject's fixed tags>,<confirmed catalog tags>", complexity=<level>,
             sections=[{"heading": "Problem", "body": "<two sentences, or what the source supports>"},
                       {"heading": "<Heading>", "body": "<plan-source path only: every other section the plan actually supports>"}])
specs_read(verb="validate", spec=<id>)   # <id>: the `id` the create returned
```

`subject`/`type`/`tags` only where step 4 resolved one; `tags`, when present, carries the **whole**
list — the subject's own fixed tags are folded in by the tool, never lost.

**A feature or epic with named stories** is N+1 creates: the stories first, each `## Problem` naming
it ("Part of the feature <title>."), then it, same metadata, its `## Tasks` the members:
`{"heading": "Tasks", "body": "### 1. Stories\n\n- [ ] S1 <story title> — spec: #<id>"}`, one line per
story. A create that fails midway stops the run: name the stories already created as loose, and what
is missing.

**A parent the request itself names** takes `specs_write(verb="link_add", epic=<parent>, spec=<id>)`.

**Refusals, all before anything is written:** `sp-bad-complexity` means step 4's computed level
is wrong: recompute and retry. `sp-stray-heading` (`source: stream`)
or `sp-write-duplicate-heading` means `sections` is malformed: fix it and retry, never split it. `sp-no-subject`/`sp-subject-unknown`/`sp-type-unknown`
means step 4 disagrees with the config RIGHT NOW: re-run `specs_read(verb="config")` and redo step 4 rather than retrying blind.
Any other backend failure is reported verbatim, with its declared remedy only.
**A failure after the issue was created** (a refusal carrying `issue`/`url`, or any `new` that
died past its POST) is never retried blind: search by exact title first
(`specs_read(verb="list", limit=200)`, every page, by title), and finish or reuse the issue that exists instead
of running `new` again: a retry duplicates.

The closing `specs_read(verb="validate", spec=<id>)` is the whole check — its own finding, if any, is named
verbatim in step 6, never swallowed.

**A write's `noteHint`: make its call**, unless the PO can't act on it or
`specs_read(verb="notes", spec=<id>)` says it.
Else: `components_read(verb="read", path=".agents/quenching/references/specs-develop/notes.md", sections=["§Writing a note"])`.
Then `specs_external(verb="push")`.
