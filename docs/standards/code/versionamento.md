---
type: standard
title: Versioning and CHANGELOG
description: The three SemVer version lines of eclume — the product (server, GPU worker, engines and web, which go up in the same deploy), the desktop app and the phone app — with the contract on its own line; where each version lives and the deploy/version.py that moves them together and checks them; when each line goes up (MAJOR, MINOR, PATCH and the 0.x rule); the Keep a Changelog format in pt-BR with the Para quem hospeda (For self-hosters) block; the app release notes taken from the CHANGELOG; the v<versão> tag on the first deploy; who writes entries (each spec's conclude, under [Unreleased]) and who cuts the version (the release act); and what each spec's conclude attaches to the merge.
resource: deploy/version.py, deploy/test_version.py, CHANGELOG.md, desktop/CHANGELOG.md, mobile/CHANGELOG.md, deploy/deploy.sh, deploy/release-desktop.sh, deploy/release-mobile.sh, .github/workflows/desktop-release.yml
tags: [code, versao, changelog, release, deploy, semver]
timestamp: 2026-12-26
audience: both
authority: current
source: holetz/eclume#128
maintainer: holetz
---

# Versioning and CHANGELOG

eclume has **three version lines**, because it has three delivery channels. The **product** — server,
GPU worker, engines and web — goes up whole in one deploy (`deploy/deploy.sh`), so it is a single version. The
**desktop app** and the **phone app** have their own updater, release and tag and talk to servers of
different versions through the contract, so they follow their own line. The **contract** (`info.version` of
v1) follows its own line, with the rule of [contrato-v1.md](../api/contrato-v1.md); each product
entry cites the contract version it carries. The **browser extension** is in no store: a person loads it by hand or
the desktop app installs it. Its version is the one of `extension/package.json`, outside `deploy/version.py`: the packing
raises it when the content changes ([browser-extension.md](browser-extension.md#the-package)), and what changes in it is
told in the product's CHANGELOG.

One version for everything would make each desktop fix bump the server and vice versa; one per pillar
would separate server and web, which never go up separately.

## Where each version lives

| Line | Fields (move together) | CHANGELOG | Tag |
|---|---|---|---|
| `product` | `version` of `server/`, `engines/` and `worker-gpu/pyproject.toml`; `web/package.json`; `web/package-lock.json` (root and `packages[""]`); the three members in `uv.lock` | `CHANGELOG.md` | `v<versão>`, on the first deploy |
| `desktop` | `desktop/src-tauri/tauri.conf.json`; `[workspace.package]` of `desktop/Cargo.toml`; its crates in `desktop/Cargo.lock` and `mobile/Cargo.lock` | `desktop/CHANGELOG.md` | `desktop-v<versão>`, at release ([desktop-distribuicao.md](desktop-distribuicao.md)) |
| `mobile` | `mobile/src-tauri/tauri.conf.json`; `[workspace.package]` of `mobile/Cargo.toml`; its crates in `mobile/Cargo.lock` | `mobile/CHANGELOG.md` | `mobile-v<versão>`, at release ([mobile-distribuicao.md](mobile-distribuicao.md)) |

- The `__version__` of the server, the worker and the engines comes from `importlib.metadata.version(...)`: there
  is no literal to forget. `/health`, `GET /api/v1/server` and the heartbeat's `worker_version`
  read it.
- `python3 deploy/version.py set <linha> <versão>` writes the version into every field of the line,
  by expression and without reformatting the files (the locks included, without network); `current <linha>` reads it.
- `python3 deploy/version.py check` fails when a field diverges, when the current version of a
  line has no section in its CHANGELOG, when the CHANGELOG does not open with `[Unreleased]`, when
  `__version__` becomes a literal again or when a migration of
  `server/src/eclume_server/db/migrations/` is not cited (by name, `NNN_assunto`) in
  `CHANGELOG.md`. `deploy/test_version.py` runs `check` over the real tree, in the `python` pillar.

## When it goes up

SemVer from the point of view of whoever self-hosts and whoever uses the app:

- **MAJOR** — whoever self-hosts must act to avoid breakage (a migration that needs intervention, a variable
  removed or renamed, a cut to `/api/v2`), or an already installed app stops working.
- **MINOR** — a new feature, a new migration, a new variable or a MINOR contract.
- **PATCH** — a fix with no migration nor contract change.
- **While the line is at `0.x`, a breaking change bumps MINOR.**
- A change that does not alter what is delivered (only docs, CI, specs, tests) bumps no version nor gets
  an entry.

## Who writes entries and who cuts the version

A spec's **conclude** writes entries; it never bumps a version. A **release act** cuts the version, once,
before the deploy or the app release that publishes it.

**The conclude** reads the spec's whole diff and, for each line it changes in what is delivered:

1. Decides the level by the section above and records it in the entry.
2. Writes the entries under `## [Unreleased]` of the line's CHANGELOG, each [at its place](#where-an-entry-goes), and, for
   the product, the Para quem hospeda (For self-hosters) block, citing every new migration by name.
3. Runs `uv run pytest deploy/test_version.py`.

It does not run `deploy/version.py set`, whether or not the line's current version was already published:
a spec merged in parallel would pick the same number as another, and the number would be fixed before the
release is knowable.

**The release act** (the maintainer, or a release spec) cuts the line when it is going to be published:

1. Takes the highest level among the `[Unreleased]` entries (the `0.x` rule above applies).
2. Runs `python3 deploy/version.py set <linha> <próxima>`.
3. Moves the `[Unreleased]` entries into a new `## [X.Y.Z] - AAAA-MM-DD` section, leaving `[Unreleased]` empty
   at the top.
4. Runs `python3 deploy/version.py check` and `uv run pytest deploy/test_version.py`.

The product's cut comes before the deploy that creates the tag, and each app's cut before `release-desktop.sh`
or `release-mobile.sh`.

`## [Unreleased]` stays at the top of every CHANGELOG and holds what has been merged and not yet published.
While the product's `[Unreleased]` has entries, the deploy does not create the tag: it asks to cut the version
first.

## CHANGELOG format

[Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/) in pt-BR:

- One section per version, the newest on top, `## [X.Y.Z] - AAAA-MM-DD` (the date of the merge that cut the
  version); below `## [Unreleased]`.
- Groups `### Adicionado`, `### Mudado`, `### Corrigido` and `### Removido`, only those that have an
  entry; each entry states the effect for the user, in one sentence, and cites the spec (`holetz/eclume#N`) in the
  product.
- In the product, **`### Para quem hospeda`**, mandatory when there is a new migration or variable:
  - the **migrations** that run, by name; the **destructive** one is marked and asks for the backup first
    ([deploy-producao.md](../../project/deploy-producao.md));
  - the new, changed or removed **environment variables**, and whether the deploy generates them or refuses without
    them;
  - the **contract version** the version carries;
  - the **compatible app versions**.
- In the apps, the entries speak to whoever uses the app: the version's section is the release note.

### Where an entry goes

Inside its group, under `[Unreleased]`, the entries are ordered by the **last digit of the spec number, then by the
number**: 910, 911, 895, 905, 906. An entry with no number goes first. Specs built side by side have neighbouring
numbers, so at the end of the list, or in the order of the numbers, two branches always write at the same place and
conflict; by the last digit they rarely do. A release act may reorder the section it cuts.

**When the merge of `main` still conflicts in a CHANGELOG**, which the first two entries after a release always do, there
is nothing to judge, and an autonomous conclude does this instead of stopping. The steps are for a CHANGELOG only: on any
other file, step 2 would drop the rest of what the branch wrote in it. A `source:` list has
[its own](monorepo.md#the-source-list-of-a-front-matter).

1. `git merge --abort`.
2. Give the file back the text of the merge base, in one commit:
   `git show "$(git merge-base HEAD origin/main)":CHANGELOG.md > CHANGELOG.md`.
3. `git merge --no-edit origin/main`: with nothing of the branch left in the file, it cannot conflict there.
4. Put the entry back at its place, in a new commit. Copy it from the history of the branch, never from memory. Right after
   the merge, the commit before step 2 is `HEAD~2`, and this prints what the branch had added:
   `git diff "$(git merge-base HEAD~2 origin/main)" HEAD~2 -- CHANGELOG.md`.
5. Check: `git diff origin/main -- CHANGELOG.md` removes nothing and adds the same lines as step 4 printed, except a group
   heading that `main` now has too.

It holds for a branch that only added entries. One that corrected or removed an entry has a real conflict, and a person
decides.

**After merging a `main` that cut a release, look for the entry.** Git puts it in the section just published, with no
conflict: `python3 deploy/version.py notes <line> Unreleased` must show it; if it does not, move it back under
`[Unreleased]`.

**`merge=union` is not used for these files.** It joins two added entries well, but where one side corrects or removes
an entry and the other adds one after it, the old text comes back; and where both add `### For those who host`, the
heading repeats and a fix lands under it. Neither gives a conflict, and `deploy/version.py check` sees neither. It
may not help on GitHub either: a reply of its Support, quoted in community discussion 9288, says it does not consider the
`.gitattributes` of a repository. That was read, not tried here.

## App release notes

The notes of `latest.json` (desktop) and of `movel.json` (phone) are the version's section in the line's
CHANGELOG, read by `python3 deploy/version.py notas <linha> <versão>` in `deploy/release-desktop.sh`, in the
`desktop-release` workflow and in `deploy/release-mobile.sh`. It is the text the desktop shows in the
"Atualizado para X" (Updated to X) notice and the phone in "Nova versão disponível" (New version available). An explicit `--notes` still wins;
without it, a version with no section (or with an empty section) refuses the release.

## Tag on deploy

`deploy/deploy.sh` reads the product version in the tree of the target commit and shows it in `--plan`. The
first deploy of a version, after the gate and the check of `/health` and the descriptor, creates the
annotated tag `v<versão>` on the published SHA and pushes it to `origin`. It does not create it on `--rollback`, when the tag
already exists nor with entries in `[Unreleased]`; a failure to create or push the tag only warns, because the
deploy is already live.

## What the conclude attaches to the merge

- For each line the spec changes in what is delivered, the entry under `[Unreleased]` of the line's CHANGELOG,
  per the section "Who writes entries and who cuts the version".
- For the product, the Para quem hospeda (For self-hosters) block with the new migrations, the variables and `info.version`.
- `deploy/test_version.py` green.
