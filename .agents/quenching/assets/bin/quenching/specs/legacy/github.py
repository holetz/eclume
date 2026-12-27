"""The old GitHub Issues store, read only: what `cq specs migrate --to git` reads and
`cq specs tracker-store` looks at. Nothing here writes: `GitHubReader` has no write method.

The transport (`_gh_run`, its refusals and the repository cache) stays in `backends/github.py`,
which the card uses too, and is reached through that module."""
from __future__ import annotations

import json

from quenching.common.output import shell_line
from quenching.specs.backends import github as gh_mod
from quenching.specs.backends.base import BackendRefusal
from quenching.specs.legacy.hybrid import (MARKER_REMEDY, SPEC_LABEL, filled, hybrid_join, hybrid_part_total,
                                           hybrid_title_join, hybrid_unwrap, hybrid_unwrap_part,
                                           marker_displaced,
                                           marker_quoted, unreadable_fields)
from quenching.specs.parse import PHASES, declared_tags, derive_info


GH_EMPTY_LISTING_REMEDY = (
    "re-run the command — this is a transport fault, not a state; if it repeats, run "
    "`gh api --paginate --slurp \"repos/<owner>/<name>/issues?state=all&per_page=100\"` by "
    "hand and look at what it prints"
)


#: Above any repository's issues: `gh` pages by itself and stops at the last one.
GH_EVERY_ISSUE = 1_000_000


def _person(value) -> bool:
    return isinstance(value, dict) and filled(value.get("login"))


#: The fields of an issue as GitHub's REST description gives them (schema `issue`): `body` and
#: `assignees` are not in its `required` list, `body` and `assignee` may be null, a label is an
#: object or its bare name. `assignee` is the older form of `assignees`, and one of the two is enough.
GH_FORMS = {
    "title": (False, filled),
    "state": (False, lambda value: isinstance(value, str) and value in ("open", "closed")),
    "body": (True, lambda value: value is None or isinstance(value, str)),
    "labels": (False, lambda value: isinstance(value, list) and all(
        filled(label.get("name") if isinstance(label, dict) else label) for label in value)),
    "assignees": (True, lambda value: isinstance(value, list) and all(map(_person, value))),
    "assignee": (True, lambda value: value is None or _person(value)),
}


def _unreadable(issue: dict) -> list[str]:
    """The fields of one issue that cannot be read. The two forms of the assignee also have to be
    there in one form at least, and must not contradict each other."""
    wrong = unreadable_fields(issue, GH_FORMS)
    if not wrong and not issue.get("assignees") and (
            issue.get("assignee") or not {"assignee", "assignees"} & set(issue)):
        wrong.append("assignees")
    return wrong


def _unread(message: str, **extra) -> BackendRefusal:
    return BackendRefusal({"code": "sp-gh-item-unreadable", "exit": 2, **extra,
                           "message": message + "; nothing was read and nothing was written"})


def _nothing_listed(action: str, said: str) -> BackendRefusal:
    return BackendRefusal({
        "code": "sp-gh-empty-listing", "exit": 2, "action": action,
        "message": f"`gh` exited 0 while {action} but returned {said}, which no complete answer "
                   "is; nothing was read and nothing was written",
        "remedy": GH_EMPTY_LISTING_REMEDY})


def _numbers(found) -> str:
    return ", ".join(f"#{n}" for n in sorted(found))


def _entry_number(issue, where: str) -> int:
    number = issue.get("number") if isinstance(issue, dict) else None
    if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
        raise _unread(f"an entry of {where} is not an issue with a number")
    return number


class GitHubReader:
    """Specs held as GitHub issues, read through `gh`: one issue is one spec, its body the whole
    document, open is `plans` and closed is `archive`.

    The listing is fetched once and kept for the life of the object; it carries every body, so
    `read_spec` costs nothing beyond it for a spec that fits in one.

    It reads the whole store or refuses (`_proved`): what calls it moves the specs elsewhere or says
    there are none, and a spec that was not read would be left behind in silence."""

    name = "github"
    #: What GitHub's answers cannot prove, for whoever moves the specs to say.
    unchecked = (
        "a closed spec that both listings of GitHub leave out, because the open count covers open "
        "issues only",
        "a spec whose text a person emptied, or put whole in a code block, and that has no `spec:` "
        "label, which reads as an ordinary issue")

    def __init__(self, repo: str, cwd: str) -> None:
        self.repo = repo
        self.cwd = cwd
        #: Numbers of the ordinary issues that only quote the spec marker, filled by the listing.
        self.quoting: list[int] = []
        # descriptor, issue number, first chunk, how many parts the marker declares,
        # issue title, native fields, the issue's own labels and when it was last updated
        self._rows: list[tuple[dict, int, str, int, str, dict, list[str], str | None]] | None = None

    # -- transport ---------------------------------------------------------- #
    def _api(self, action: str, *argv: str, stdin: str | None = None):
        """One `gh api` call, parsed. Raises `BackendRefusal` for every way it can fail."""
        code, out, err, attempts = gh_mod._gh_result(
            gh_mod._gh_run(self.cwd, "api", *argv, stdin=stdin))
        if code != 0:
            raise BackendRefusal(gh_mod.gh_refusal(action, code, out, err, attempts))
        try:
            return json.loads(out or "null")
        except json.JSONDecodeError as e:
            # Not an API error — gh exited 0 and handed back something unparseable. Named
            # separately so it can never be read as "GitHub said no".
            raise BackendRefusal({
                "code": "sp-gh-bad-response", "exit": 2, "action": action,
                "attempts": attempts,
                "message": f"`gh api` exited 0 while {action} but its output is not JSON: {e}",
            }) from e

    # -- the listing, fetched once ------------------------------------------- #
    def _load(self) -> list[tuple[dict, int, str, int, str, dict, list[str], str | None]]:
        if self._rows is not None:
            return self._rows
        # `--slurp` because `--paginate` alone concatenates one JSON array per page, which
        # is not a JSON document. state=all: `archive` is the closed half of the tracker,
        # so a default (open-only) listing would report every archived spec as missing.
        action = "listing the repository's issues"
        # Read now and before the listing: an issue opened later only makes the listing longer.
        counted = self._counted_open()
        pages = self._api(action, "--paginate", "--slurp",
                          f"repos/{self.repo}/issues?state=all&per_page=100")
        # THE SHAPE IS ASSERTED HERE and nowhere else: this is the one caller that knows it
        # asked for a list of pages, and the whole front is derived from what it returns —
        # a listing that silently comes back empty reports every spec in the repository as
        # missing, with `ok: true` and exit 0.
        self._proved(action, pages, counted)
        rows: list[tuple[dict, int, str, int, str, dict, list[str], str | None]] = []
        for page in pages:
            for issue in (page or []):
                if not isinstance(issue, dict) or "pull_request" in issue:
                    # GitHub models a pull request AS an issue, so `/issues` answers with
                    # both. A PR can never be a spec, and one that happened to carry the
                    # marker would otherwise be listed and then written over.
                    continue
                head, parts = hybrid_unwrap(issue.get("body") or "")
                if not parts:
                    # The marker, not its optional legacy payload, distinguishes specs from
                    # ordinary issues.
                    continue
                phase = "archive" if issue.get("state") == "closed" else "plans"
                number = int(issue.get("number") or 0)
                rows.append(({
                    "id": number, "phase": phase, "folder": phase, "legacy": False,
                    "path": issue.get("html_url")
                            or f"https://github.com/{self.repo}/issues/{number}",
                }, number, head, parts, str(issue.get("title") or ""), self._native_fields(issue),
                    self._issue_labels(issue), issue.get("updated_at")))
        self._rows = rows
        return rows

    def _proved(self, action: str, pages, counted: int) -> None:
        """Refuse a listing that is not the whole repository, or a row whose text cannot be told.

        The second answer is `gh issue list`, another API (GraphQL), which names every issue with
        its state, closed ones included. A null or blank text is an ordinary issue's only when that
        answer says it is blank too and no `spec:` label says a spec was there. An open one that
        both leave out makes them shorter than `counted`, the repository's own open count."""
        if pages is None or pages == []:
            raise _nothing_listed(action, "nothing" if pages is None else "zero pages")
        if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
            raise _unread(f"`gh` answered something that is not a list of pages while {action}")
        issues = [(_entry_number(issue, "a page of the issue listing"), issue)
                  for page in pages for issue in page
                  if not (isinstance(issue, dict) and "pull_request" in issue)]
        blank = {}
        for number, issue in issues:
            wrong, body = _unreadable(issue), issue.get("body")
            if "body" not in wrong and not filled(body):
                blank[number] = issue
            # An ordinary issue is not read any further than its text and state, and never moves.
            if {"body", "state"} & set(wrong) or wrong and (number in blank or hybrid_unwrap(body)[1]):
                raise _unread(f"the listing brought issue #{number} with no readable "
                              f"{', '.join(wrong)}", issue=number)
        seen = [(number, issue.get("state")) for number, issue in issues]
        said = self._every_issue(bool(blank))
        differ = {n for n, _ in set(seen) ^ {(n, state) for n, (state, _) in said.items()}}
        if len(seen) != len(said):          # one listed twice has the right set and not the count
            numbers = [n for n, _ in seen]
            differ |= {n for n in numbers if numbers.count(n) > 1}
        if differ:
            raise BackendRefusal({
                "code": "sp-gh-listing-mismatch", "exit": 2, "issues": sorted(differ),
                "message": f"two listings of {self.repo} disagree about {_numbers(differ)}: one was "
                           "cut short, or an issue changed meanwhile; nothing was read and nothing "
                           "was written",
                "remedy": "run it again; if it disagrees again, look at the issues named"})
        listed = sum(state == "open" for _, state in seen)
        if listed < counted:
            raise BackendRefusal({
                "code": "sp-gh-short-listing", "exit": 2, "action": action, "observed": listed,
                "openIssues": counted,
                "message": f"{self.repo} says it has {counted} open issue(s) and both listings "
                           f"brought {listed}: they were cut short, or an issue was closed just now "
                           "and the count does not have it yet, so run it again in a few minutes; "
                           "nothing was read and nothing was written"})
        displaced = {number for number, issue in issues
                     if marker_displaced(issue.get("body"), self._by_tool(issue))}
        if displaced:
            raise _unread(f"{_numbers(displaced)}: the text holds the hidden marker of a spec, and "
                          f"not at its start; {MARKER_REMEDY}", issues=sorted(displaced))
        self.quoting = sorted(number for number, issue in issues
                              if marker_quoted(issue.get("body"), self._by_tool(issue)))
        for number, issue in blank.items():
            if said[number][1].strip() or self._by_tool(issue):
                raise _unread(f"issue #{number} holds a spec, and its text came back empty",
                              issue=number)

    def _by_tool(self, issue: dict) -> bool:
        """Whether the issue has a label only the tool writes, on a spec or a card."""
        return any(name.startswith(SPEC_LABEL) for name in self._issue_labels(issue))

    def _counted_open(self) -> int:
        """How many issues the repository says it has open, or the refusal when it does not say.
        GitHub counts issues there and no pull request, as the listing does once those are out."""
        count = self._reread_open_issues()
        if count is None or count < 0:
            raise BackendRefusal({
                "code": "sp-gh-count-unread", "exit": 2,
                "message": f"`gh repo view` did not say how many issues {self.repo} has open, so "
                           "nobody can say that a listing of them is whole; nothing was read and "
                           "nothing was written",
                "remedy": "run `" + shell_line(["gh", "repo", "view", self.repo, "--json", "issues"])
                          + "` by hand, repair what it says and run this again"})
        return count

    def _every_issue(self, with_text: bool) -> dict[int, tuple[str, str]]:
        """`{number: (state, text)}` of every issue, open and closed, from the second API; the text
        is asked for only when some row needs it."""
        action = "listing every issue a second time"
        code, out, err, attempts = gh_mod._gh_result(gh_mod._gh_run(
            self.cwd, "issue", "list", "--repo", self.repo, "--state", "all", "--json",
            "number,state" + (",body" if with_text else ""), "--limit", str(GH_EVERY_ISSUE)))
        if code != 0:
            raise BackendRefusal(gh_mod.gh_refusal(action, code, out, err, attempts))
        try:
            rows = json.loads(out or "null")
        except json.JSONDecodeError as e:
            raise _unread(f"`gh` exited 0 while {action} but its output is not JSON: {e}") from e
        if rows is None:
            raise _nothing_listed(action, "nothing")
        if not isinstance(rows, list):
            raise _unread(f"`gh` answered something that is not a list while {action}")
        found = {}
        for row in rows:
            number = _entry_number(row, "the second issue listing")
            text = row.get("body") if with_text else ""
            if not isinstance(row.get("state"), str) or not isinstance(text, str):
                raise _unread(f"the second listing brought issue #{number} with no readable state "
                              "or text", issue=number)
            found[number] = row["state"].lower(), text
        return found

    def _reread_open_issues(self) -> int | None:
        """The repository's open-issue count read afresh, or `None` when `gh` cannot say."""
        code, out, _err, _attempts = gh_mod._gh_result(
            gh_mod._gh_run(self.cwd, "repo", "view", self.repo, "--json", "issues"))
        if code != 0 or not out.strip():
            return None
        try:
            parsed = json.loads(out)
        except json.JSONDecodeError:
            return None
        issues = parsed.get("issues") if isinstance(parsed, dict) else None
        count = issues.get("totalCount") if isinstance(issues, dict) else None
        return count if isinstance(count, int) and not isinstance(count, bool) else None

    def _issue_labels(self, issue: dict) -> list[str]:
        """Every label name on `issue`, RAW — the `spec:` rendering included. What the
        spec declares is `declared_tags` over the result."""
        names = [lbl.get("name") if isinstance(lbl, dict) else lbl
                 for lbl in (issue.get("labels") or [])]
        return [str(name) for name in names if name]

    def _native_fields(self, issue: dict) -> dict:
        """`tags`/`assignee`, reassembled from `labels`/`assignees` — the READ half of
        `## Design` §Stored is not projected. GitHub allows several assignees; the
        canonical field is singular, so only the first is reflected — the same restriction
        the schema already puts on every backend. `start`/`target` have no honest native
        counterpart here (no scheduling fields on an issue) and stay in the document,
        exactly as `date:` already does.

        EVERY `spec:` LABEL IS EXCLUDED. That surface carries two mechanisms — this storage
        and the rendering of derived state `derive_labels` computes — and the reserved prefix
        is what keeps them from reading each other's writes as the spec's own declared
        content. Reassembling one would make the very next write reaffirm a rendered label as
        a tag the document claims."""
        out: dict = {}
        labels = declared_tags(self._issue_labels(issue))
        if labels:
            out["tags"] = labels
        assignees = [a.get("login") for a in (issue.get("assignees") or [issue.get("assignee")])
                    if isinstance(a, dict) and a.get("login")]
        if assignees:
            out["assignee"] = assignees[0]
        return out

    # -- the five primitives -------------------------------------------------- #
    def list_specs(self, phase: str | None = None) -> list[dict]:
        rows = [dict(d) for d, _, _, _, _, _, _, _ in self._load()
                if phase is None or d["phase"] == phase]
        return sorted(rows, key=lambda r: (PHASES.index(r["phase"]), r["id"]))

    def read_spec(self, spec_id: str | int) -> tuple[dict | None, dict]:
        """One spec, by the number GitHub allocated.

        TWO PATHS TO THE SAME `info`, and which one runs is decided by what the process
        already paid for, never by the caller:

        - **The cache is cold** — the normal case, and what the native ID is FOR. One
          `GET /issues/<n>` fetches the single item: measured 0.4 s / 7.7 KB against a
          repository of 157 specs, where finding the same document by a slug buried in every
          body cost 3.8 s and 5.25 MB.
        - **The cache is warm** — `list_specs` already paginated the tracker, so every
          document is in hand. Going back to the wire for one of them is a request that
          buys nothing: `cq specs list --json` reads all 157 and, measured before this
          branch, that turned 4.8 s into 78 s of single-item GETs.

        Neither path derives anything of its own — both hand the same canonical document to
        `derive_info`, which is what `spec-backend.md` §The interface is the document
        requires. A row from a listing this process just made and a row fetched now are the
        same fact; nothing here re-reads the wire to confirm it."""
        try:
            number = int(spec_id)
        except (TypeError, ValueError):
            return None, {"code": "sp-unknown-id", "exit": 1, "id": spec_id,
                          "message": f"no spec with id '{spec_id}'"}
        if self._rows is not None:
            row = next((r for r in self._rows if r[1] == number), None)
            if row is None:
                return None, {"code": "sp-unknown-id", "exit": 1, "id": spec_id,
                              "message": f"no spec with id '{spec_id}'"}
            descriptor, _, head, parts, title, native_fields, labels, updated_at = row
            return self._assemble(dict(descriptor), number, head, parts, title,
                                  native_fields, labels, updated_at), {}
        issue = self._api(f"reading issue #{number}", f"repos/{self.repo}/issues/{number}")
        head, parts = hybrid_unwrap((issue or {}).get("body") or "")
        if not parts:
            return None, {"code": "sp-unknown-id", "exit": 1, "id": spec_id,
                          "message": f"no spec with id '{spec_id}'"}
        phase = "archive" if issue.get("state") == "closed" else "plans"
        spec = {
            "id": number, "phase": phase, "folder": phase, "legacy": False,
            "path": issue.get("html_url")
                    or f"https://github.com/{self.repo}/issues/{number}",
        }
        return self._assemble(spec, number, head, parts, str(issue.get("title") or ""),
                              self._native_fields(issue), self._issue_labels(issue),
                              issue.get("updated_at")), {}

    def _assemble(self, spec: dict, number: int, head: str, parts: int, native_title: str,
                  native_fields: dict, labels: list[str], updated_at: str | None = None) -> dict:
        """The one derivation both read paths go through, so neither can drift from the
        other about what a spec's `info` holds."""
        full_text = head if parts <= 1 else self._joined(number, head, parts)
        info = derive_info(spec, hybrid_title_join(full_text, native_title))
        info["frontmatter"].update(native_fields)
        info["_github_parts"] = parts
        info["_github_labels"] = labels
        if updated_at:
            info["_github_updated_at"] = updated_at
        return info

    # -- the continuation comments a spilled document uses --------------------- #
    def _comments(self, number: int) -> list[dict]:
        action = f"listing comments on #{number}"
        pages = self._api(action, "--paginate", "--slurp",
                          f"repos/{self.repo}/issues/{number}/comments?per_page=100")
        if pages is None or pages == []:
            raise _nothing_listed(action, "nothing" if pages is None else "zero pages")
        if not isinstance(pages, list) or not all(
                isinstance(page, list) and all(isinstance(c, dict) and isinstance(
                    c.get("body"), str) for c in page) for page in pages):
            raise _unread(f"a comment of spec #{number} came back with no readable text",
                          issue=number)
        return pages

    def _part_comments(self, number: int) -> list[tuple[int, dict]]:
        """`(index, comment)` for this issue's continuation comments, in part order.

        Ordinary discussion on a spec issue stays possible and is skipped here, the same way
        `_load` skips an issue without the spec marker: a store that assumed every comment was
        its own would eat a human's note the first time somebody left one."""
        found: list[tuple[int, dict]] = []
        for page in self._comments(number):
            for comment in (page if isinstance(page, list) else [page]):
                index, _, _ = hybrid_unwrap_part((comment or {}).get("body") or "")
                if index:
                    found.append((index, comment))
        found.sort(key=lambda row: row[0])
        return found

    def _joined(self, number: int, head: str, parts: int) -> str:
        """The whole document for a spilled spec — one extra call, made only when the marker
        on the body says there is more.

        A part the marker promised and the comments do not hold is a REFUSAL, not a shorter
        document: silently returning the head would hand every downstream command a spec whose
        `## Tasks` simply stops, and the next write would then persist that truncation as the
        new truth. Parts are matched by their own index and total, each exactly once: a part held
        twice beside a missing one has the right count and is another document."""
        chunks = [(head, False)]      # nothing precedes the head, so its flag is unused
        held = []
        for index, comment in self._part_comments(number):
            body = comment.get("body") or ""
            _, chunk, eol = hybrid_unwrap_part(body)
            chunks.append((chunk, eol))
            held.append((index, hybrid_part_total(body)))
        if held != [(index, parts) for index in range(2, parts + 1)]:
            said = ", ".join(f"{index}/{total}" for index, total in held) or "none"
            raise BackendRefusal({
                "code": "sp-gh-parts-missing", "exit": 2, "issue": number,
                "found": len(chunks), "declared": parts,
                "message": f"issue #{number} declares {parts} document parts and "
                           f"{len(chunks)} are present (in its comments: {said}) — a continuation "
                           f"comment was deleted or repeated, or a "
                           f"multi-part write was interrupted before it finished; "
                           f"nothing was read and nothing was written",
            })
        return hybrid_join(chunks)


def open_github_reader(cwd: str) -> tuple[GitHubReader | None, dict]:
    """The reader of the repository `cwd` belongs to, or the refusal that says why not."""
    repo, _count, err = gh_mod.resolve_github_repo(cwd)
    return (None, err) if err else (GitHubReader(repo, cwd), {})
