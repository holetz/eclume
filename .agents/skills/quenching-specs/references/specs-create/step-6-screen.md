# /quenching-specs create — step 6, the one screen: capture, correction and direction

Resolve the tool per
[align/tool-resolution.md](.agents/quenching/references/align/tool-resolution.md)
§Resolving the tool; branch on the **exit code** (0 ok · 1 findings · 2 refusal), never on prose.

```text
components_read(verb="read", path=".agents/quenching/references/specs-develop/report-mold.md", sections=["§The report mold"], rules_only=true)
```

**First, the parent** of a new story or feature the request placed nowhere (a feature's is an epic):
one lean read of the open epics and features, never their documents.

```bash
.agents/quenching/bin/cq specs list --json | python3 -c 'import json,sys;[print(s["id"],s["level"] or s["records"],s["title"]) for s in json.load(sys.stdin)["specs"] if s["level"] in ("epic","feature") or {"spec:epic","spec:feature"}&set(s["records"])]'  # cli: flag
```

Offer the one that fits, with the reason; with none, the spec is loose.

Emit §The report mold's fixed header, then one body block: **what was created, with its level**
("Epic #12", "Feature #13 with 3 stories", "Story #14 in feature #13", or "Story #14, loose"), what
was written and what was presumed and why, and each PO note step 5 wrote. By path:

| Path | What the body block shows |
| --- | --- |
| sentence | the descriptive title and drafted `## Problem` text **in full**, exactly what a human wants to check about the capture. Plus subject, type, tags and `complexity`, each with its one-line reason |
| plan source | subject, type, tags and `complexity` (each reasoned), and the **list** of sections filled with the task count. **Never the bodies** — the plan is large and the human just wrote it |

Then the next-step block — `/quenching-specs develop <id>` (a feature's first story) — and **one**
decision sheet ([questions.md](.agents/quenching/references/specs-develop/questions.md) §The four shared mechanics §1), immediately after. Two options, labelled in the declared language (an epic is not built, so recommend B for it):

A. **Develop now (recommended)** — narrate, then invoke `quenching-specs develop <id>` through
   the **Skill** tool, with no sentence declared. Whether that pass asks anything is the
   `complexity` shown on this sheet: `high` and `xhigh` ask, `low` and `medium` answer from
   evidence and park the rest in `## Open Decisions`; correcting it in the reply is how the human
   chooses to be asked or not.
B. **Stop here** — nothing more is invoked; the report above is the whole of this run.

The same sheet carries, when it applies, one more item each: **the parent** (`link_add` on yes, or
leave loose) and **the split** of a plan into a feature with one story each (on yes, create the stories,
then `section_write` their items as the captured spec's `## Tasks`). With nobody to answer, neither
is done, and the report says so with the offered parent's id.

**The correction is free text in the reply**, invited explicitly by the sheet ("…or correct any
presumption in your reply before continuing"). Apply a correction with the deterministic verb that owns the field — `specs_write(verb="tags", spec=<id>, value=<whole list>)`
(fixed tags included, or they are lost), `specs_write(verb="record", spec=<id>, name="priority",
fields={"complexity": "<level>", "date": "<today>"})`, `specs_write(verb="section_write", spec=<id>, heading="<Heading>", body=<body>)` — **and only
then** honour whichever of the two options the same reply also names. A reply that names
no direction falls to B.
