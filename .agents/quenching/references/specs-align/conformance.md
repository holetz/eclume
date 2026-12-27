# Specs store conformance

This reference defines the checks for the specs front. The documents on the `quenching` branch are
the source of truth and tracker cards are their projection; `.agents/quenching/bin/cq specs` is the uniform surface that
reads and writes both. A repository whose `backend` still names a tracker, `github` or `azure-boards`,
is refused (`sp-store-tracker-retired`, exit 2) until `.agents/quenching/bin/cq specs migrate --to git` moves its specs.

## Store configuration

Every repository keeps its specs on the `quenching` branch of `origin`: `"backend": "git"` is accepted
and changes nothing. The target's `.agents/quenching.json` (or the legacy `.claude/quenching.json`) may
declare the card and project conventions; the branch's `quenching.json` holds the specs-axis keys.

A file that names no store is asked about once: with no `quenching` branch, the first command looks in
the tracker of the host. Specs there refuse as above. No answer lets reads go on with a warning and
refuses every write (`sp-store-tracker-unknown`); repair the login, or declare `"backend": "git"` when
no spec was ever kept there.

Configuration is validated before any write:

- The git store requires a remote that holds, or can receive, the `quenching` branch.
- A card provider requires a resolvable repository (GitHub) or the placement needed to create a
  work item (Azure Boards).
- The card is off unless `specs.card.provider` is declared.
- An unknown backend refuses; it never falls back to another store.

The configuration details and defaults live in
[plugin-configuration.md](plugin-configuration.md).

## Probes

Run the store checks before reading or changing a spec:

```text
specs_read(verb="doctor")
specs_read(verb="config")
specs_read(verb="validate")
```

Exit `0` means the store and fetched front are conformant. Exit `1` reports findings that a
human or the owning lifecycle command must resolve. Exit `2` is a refusal: authentication,
store selection, or required configuration is missing or invalid.

## Lifecycle ownership

`create`, `develop`, `execute`, `status`, `triage`, and `conclude` own the spec lifecycle.
There is no installer step for the specs branch: the first write creates it, and
`.agents/quenching/bin/cq specs migrate --to git` moves the specs of a tracker onto it. A complete spec is closed by
`conclude`, which records the outcome in the spec and distils durable knowledge into the OKF
bundle.

## Finding policy

Findings name the store or card provider, the missing configuration, and the command that owns the
repair. The checks must not invent a path, fabricate a phase, or offer a second store.

| Finding of `specs_read(verb="doctor")` | Severity | Means |
| --- | --- | --- |
| `sp-store-tracker-retired` | error | the file names a tracker, or names nothing and the specs are in one |
| `sp-store-tracker-unknown` | error | nobody could say whether a tracker still holds specs; writes refuse |
| `sp-tracker-specs-left` | warn | a tracker holds specs the branch lacks; `migrate --to git --from <tracker>` moves them |
| `sp-store-key-ignored` | info | `"backend": "git"` is declared; it changes nothing |
| `sp-card-undeclared` | warn | specs have a card and `specs.card.provider` is not declared |
