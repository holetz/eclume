"""The rules of a repair: one branch that closes the findings of one review, checked by the same
reviewer before the merge.

Its cases and its reviews are the spec's `repair.json` artifact, `{base, cases, red, rounds}`, and
its `repair` record, `{review, findings, round, state, date}`, is computed from them: both are
written only by `cq specs repair-set`, in one commit. A CASE is one input with the result it should
give, on the side `refuse` (the wrong result must stop) or `pass` (what is right today must stay
right). A ROUND is one review of one head, with the defects that counted and the files of the place
each was in. The second defect in one place stops the repair.

What is checked is that the cases exist, never that they are enough: that is the reviewer's work.
Every function here is pure. A refusal is raised as the store's, with nothing written."""
from __future__ import annotations

import hashlib
import json
import re

from quenching.specs.findings import PERSON, blank, refuse
from quenching.specs.findings import place as where_of
from quenching.specs.okrs import writable
from quenching.specs.parse.fields import has_email

ARTIFACT = "repair.json"
STATES = ("open", "defect", "clean", "stopped")
PICKED = "picked"                          # the `review` of a repair of findings of no review
KINDS, SIDES, BASES = ("report", "sibling"), ("refuse", "pass"), ("red", "green")
REVIEWERS, ANSWERS = ("resumed", "fresh"), ("accept", "defect")
NOBODY = "-"                               # `of` of an input that comes from no finding

_SHA = re.compile(r"[0-9a-f]{7,40}")
_TEST = re.compile(r"(^|/)(tests?|__tests__)/|(^|/)test_[^/]*$|_test\.[^/]+$|\.(test|spec)\.[^/]+$")


def review_of(finding: dict) -> str | None:
    """The review a finding is of, `<spec>@<first seven digits of the head>`, or None. Two findings
    are of one review when this is the same."""
    source = finding["source"]
    if source["stage"] != "review" or not (source.get("spec") and source.get("commit")):
        return None
    return f"{source['spec']}@{source['commit'][:7].lower()}"


# -- the artifact --------------------------------------------------------------- #
def _texts(held, *keys) -> bool:
    return isinstance(held, dict) and all(isinstance(held.get(k), str) for k in keys)


def read(text: str | None) -> dict | None:
    """The stored `repair.json` as `{base, cases, red, rounds}`, empty when there is none, or None
    when it is not one."""
    if text is None:
        return {"base": None, "cases": [], "red": [], "rounds": []}
    try:
        doc = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(doc, dict) or set(doc) != {"base", "cases", "red", "rounds"} \
            or not (doc["base"] is None or isinstance(doc["base"], str)) \
            or not all(isinstance(doc[k], list) for k in ("cases", "red", "rounds")) \
            or not all(_texts(c, "finding", "kind", "side", "input", "expect", "test", "base")
                       for c in doc["cases"]):
        return None
    for one in doc["rounds"]:
        if not _texts(one, "head", "date", "reviewer", "digest", "file") \
                or not isinstance(one.get("defects"), list) \
                or not all(_texts(d, "input", "of") and isinstance(d.get("files"), list)
                           and d["files"] and all(isinstance(f, str) for f in d["files"])
                           for d in one["defects"]):
            return None
    return doc


def render(doc: dict) -> str:
    """The artifact as stored, or the refusal of a text a public store does not take."""
    text = json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
    if not writable(text):
        raise refuse("sp-repair-invalid", "a text holds a lone surrogate, which no file can keep")
    if has_email(text):
        raise refuse("sp-email-in-text", "a repair takes no e-mail")
    return text


def _given(text: str, what: str) -> dict:
    try:
        doc = json.loads(text)
    except (ValueError, RecursionError):
        doc = None
    if not isinstance(doc, dict):
        raise refuse("sp-repair-invalid", f"{what} is one JSON object")
    return doc


def _digest(value) -> str:
    said = json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(said.encode()).hexdigest()


def digest(doc: dict) -> str:
    """What a review covers of the list of cases: another list asks for another review."""
    return _digest([doc["base"], doc["cases"], doc["red"]])


# -- the list of cases ------------------------------------------------------------ #
def cases_given(text: str, findings: list[str]) -> dict:
    """`{base, cases, red}` of a `--cases` file, its shape checked. The rounds are never taken from
    a file: with them, writing the cases again would set the count back to zero."""
    doc = _given(text, "the list of cases")
    if "rounds" in doc:
        raise refuse("sp-repair-invalid", "the list of cases carries no `rounds`: a review alone "
                     "writes them, with `--review`")
    if set(doc) != {"base", "cases", "red"} or not isinstance(doc["cases"], list) \
            or not isinstance(doc["red"], list):
        raise refuse("sp-repair-invalid", "the list of cases is `{base, cases: [...], red: [...]}`")
    if not isinstance(doc["base"], str) or not _SHA.fullmatch(doc["base"].lower()):
        raise refuse("sp-repair-invalid", "`base` is the commit the tests failed on, 7 to 40 hex "
                     "digits")
    for n, case in enumerate(doc["cases"], 1):
        if not _texts(case, "finding", "kind", "side", "input", "expect", "test", "base") \
                or case["kind"] not in KINDS or case["side"] not in SIDES \
                or case["base"] not in BASES:
            raise refuse("sp-repair-invalid", f"case {n} is `finding`, `kind` "
                         f"({'|'.join(KINDS)}), `side` ({'|'.join(SIDES)}), `input`, `expect`, "
                         f"`test` and `base` ({'|'.join(BASES)}), each a text")
        if case["finding"] not in findings:
            raise refuse("sp-repair-invalid", f"case {n} names `{case['finding']}`, which is no "
                         "finding of this repair")
    if not all(_texts(r, "test") for r in doc["red"]):
        raise refuse("sp-repair-invalid", "each entry of `red` names its `test`")
    return {"base": doc["base"].lower(), "cases": doc["cases"], "red": doc["red"]}


def _real(case: dict) -> bool:
    """Whether the case says what the real program gave, or why there is none to ask."""
    held = case.get("real")
    if not isinstance(held, dict):
        return False
    if set(held) == {"none"}:
        return isinstance(held["none"], str) and not blank(held["none"])
    return _texts(held, "how", "output") and not blank(held["how"]) and type(held.get("exit")) is int


def _named(test: str) -> bool:
    path, _, name = test.partition("::")
    return bool(path.strip() and name.strip())


def _went_red(doc: dict, test: str) -> bool:
    return any(r["test"] == test and type(r.get("exit")) is int and r["exit"] != 0
               and isinstance(r.get("command"), str) and r["command"].strip()
               and isinstance(r.get("line"), str) and not blank(r["line"]) for r in doc["red"])


def guards(doc: dict, finding: str) -> list[dict]:
    """The siblings a fix of `finding` can break: green on the base, on the side its report is not."""
    mine = [c for c in doc["cases"] if c["finding"] == finding]
    sides = {c["side"] for c in mine if c["kind"] == "report"}
    return [c for c in mine if c["kind"] == "sibling" and c["base"] == "green"
            and sides - {c["side"]}]


def _of_one(doc: dict, finding: str) -> list[str]:
    """What the list lacks for one finding."""
    mine = [c for c in doc["cases"] if c["finding"] == finding]
    reports = [c for c in mine if c["kind"] == "report"]
    siblings = [c for c in mine if c["kind"] == "sibling"]
    out = [] if reports else ["no case of what was reported (`kind: report`)"]
    out += [f"the reported case did not fail on the base: {_short(c['input'])}"
            for c in reports if c["base"] != "red"]
    out += [f"no sibling on the {side} side" for side in SIDES
            if not any(c["side"] == side for c in siblings)]
    if reports and siblings and not guards(doc, finding):
        out.append("no sibling on the other side of the report passes on the base")
    seen: set[str] = set()
    for case in mine:
        said, shown = case["input"].strip(), _short(case["input"])
        if not case["input"] or not case["expect"].strip():
            out.append(f"a case with no input or no expected result: {shown}")
        if said in seen:
            out.append(f"the same input twice: {shown}")
        seen.add(said)
        if case["kind"] == "sibling" and blank(case.get("varies") if isinstance(
                case.get("varies"), str) else ""):
            out.append(f"a sibling that does not say what it `varies`: {shown}")
        if not _real(case):
            out.append("a case with no `real`, the `{how, exit, output}` of the real program or "
                       f"`{{none: <why>}}`: {shown}")
        if not _named(case["test"]):
            out.append(f"a case whose `test` is not `path::name`: {shown}")
        elif case["base"] == "red" and not _went_red(doc, case["test"]):
            out.append("a red case with no entry of its own in `red`, with its command, an exit "
                       f"other than 0 and the line that failed: {_short(case['test'])}")
    return out


def _short(text: str) -> str:
    """A text of a case on one line of a message, cut."""
    said = json.dumps(text, ensure_ascii=True)
    return said if len(said) <= 80 else said[:77] + '..."'


def incomplete(doc: dict, findings: list[str]) -> list[dict]:
    """`[{finding, problem}]`: what the list of cases lacks for the findings of the repair. A case
    of a finding that left is not read."""
    if not findings:
        return [{"finding": None, "problem": "the repair holds no finding"}]
    out = [{"finding": one, "problem": why} for one in findings for why in _of_one(doc, one)]
    inputs = {c["input"].strip() for c in doc["cases"]}
    for one in doc["rounds"]:
        for defect in one["defects"]:
            if defect["input"].strip() not in inputs and defect["of"] in (NOBODY, *findings):
                out.append({"finding": None if defect["of"] == NOBODY else defect["of"],
                            "problem": "a defect of an earlier review is no case: "
                                       f"{_short(defect['input'])}"})
    return out


def refuse_incomplete(problems: list[dict]) -> None:
    if problems:
        said = "; ".join(f"{p['finding'] or 'the repair'}: {p['problem']}" for p in problems[:5])
        more = f"; and {len(problems) - 5} more" if len(problems) > 5 else ""
        raise refuse("sp-repair-incomplete", f"the list of cases is not complete — {said}{more}",
                     problems=problems)


# -- the places ------------------------------------------------------------------- #
def places(findings: dict[str, dict], tasks: list[dict]) -> dict[str, list[str]]:
    """`{finding id: files}`: the place of each finding. It is the files that are no test of its
    `where` and of the `files:` of the task that names it, the tests when there is no other, and
    findings that share a file share the place."""
    held: dict[str, set[str]] = {}
    for ident, finding in findings.items():
        files = {w["path"] for w in (finding or {}).get("where") or []}
        for task in tasks:
            if ident in task["text"]:
                files.update(f.split(" (")[0].strip() for f in task["files"])
        held[ident] = {f for f in files if not _TEST.search(f)} or files or {f"finding:{ident}"}
    joined = True
    while joined:
        joined = False
        for one in held:
            for other in held:
                if held[one] != held[other] and held[one] & held[other]:
                    held[one] = held[other] = held[one] | held[other]
                    joined = True
    return {ident: sorted(files) for ident, files in held.items()}


def _place(path: str | None, of: str, held: dict[str, list[str]]) -> list[str]:
    """The files of the place a defect counts in: the one its path is in, else the one of the
    finding it comes from, else every one."""
    for files in held.values():
        if path in files:
            return files
    return held[of] if of in held else sorted({f for files in held.values() for f in files})


# -- one review --------------------------------------------------------------------- #
def review_given(text: str) -> dict:
    """A `--review` file, its shape checked: `{head, reviewer, inputs, checks}`, `none: true` in the
    place of `inputs` for a reviewer that named none."""
    doc = _given(text, "the review")
    if unknown := sorted(set(doc) - {"head", "reviewer", "inputs", "none", "checks"}):
        raise refuse("sp-repair-invalid", f"a review holds no {', '.join(map(_short, unknown))}")
    head, inputs, checks = doc.get("head"), doc.get("inputs"), doc.get("checks")
    if not isinstance(head, str) or not _SHA.fullmatch(head.lower()) \
            or doc.get("reviewer") not in REVIEWERS:
        raise refuse("sp-repair-invalid", "a review says the `head` that was read, 7 to 40 hex "
                     f"digits, and its `reviewer` ({'|'.join(REVIEWERS)})")
    none = doc.get("none") is True
    if none and inputs:
        raise refuse("sp-repair-invalid", "a review has `inputs` or `none: true`, not both")
    if not none and not inputs:
        raise refuse("sp-repair-not-run", "the review names no input: `none: true` is what a "
                     "reviewer that found none answers")
    for held, name in ((inputs or [], "inputs"), (checks or [], "checks")):
        if not isinstance(held, list) or not all(_texts(i, "input") and i["input"] for i in held):
            raise refuse("sp-repair-invalid", f"`{name}` is a list of objects with their `input`")
    return {"head": head.lower(), "reviewer": doc["reviewer"], "inputs": inputs or [],
            "checks": checks or []}


def _ran(item: dict) -> bool:
    return _texts(item, "base", "tip") and bool(item["base"].strip() and item["tip"].strip())


def _fails(item: dict, expect: str, where: str) -> bool:
    return item[where].strip() != expect.strip()


def _not_run(shown: str, why: str) -> Exception:
    return refuse("sp-repair-not-run", f"{why}: {shown}")


def _input(item: dict, findings: list[str]) -> tuple[dict, bool]:
    """One input the reviewer named, as stored, and whether it is a defect of this repair."""
    shown, of = _short(item["input"]), item.get("of", NOBODY)
    if of != NOBODY and of not in findings:
        raise refuse("sp-repair-invalid", f"`of` is a finding of this repair or `{NOBODY}`: {shown}")
    path = where_of(item["where"]) if item.get("where") is not None else None
    kept = {"input": item["input"], "of": of, **({"where": path} if path else {})}
    if "notRun" in item:
        why = item["notRun"]
        if not isinstance(why, str) or blank(why) or item.get("answer") not in ANSWERS \
                or item.get("by") != PERSON:
            raise _not_run(shown, "an input that cannot be run says why (`notRun`) and takes the "
                           f"person's `answer` ({'|'.join(ANSWERS)}) with `by: {PERSON}`")
        return {**kept, "notRun": why, "answer": item["answer"], "by": PERSON}, \
            item["answer"] == "defect"
    if not _ran(item):
        raise _not_run(shown, "an input with no result on the `base` and on the `tip`")
    if path is None or not _texts(item, "expect", "why") or not item["expect"].strip():
        raise refuse("sp-repair-invalid", f"an input says what to `expect`, `where` and `why`: {shown}")
    kept |= {k: item[k] for k in ("expect", "why", "base", "tip")}
    return kept, _fails(item, item["expect"], "tip") and (
        of != NOBODY or not _fails(item, item["expect"], "base"))


def _checked(given: dict, doc: dict, findings: list[str]) -> list[tuple[dict, bool]]:
    """The two results of each reported case and of one sibling it can break, by finding. One that
    fails on the tip is a defect."""
    out, cases = [], {(c["finding"], c["input"]): c for c in doc["cases"]}
    seen: set[tuple[str, str]] = set()
    for item in given["checks"]:
        key = (item.get("finding"), item["input"])
        case = cases.get(key)
        if case is None:
            raise refuse("sp-repair-invalid", f"a check of no case: {_short(item['input'])}")
        if not _ran(item):
            raise _not_run(_short(item["input"]), "a case with no result on the `base` and on the "
                           "`tip`")
        seen.add(key)
        out.append(({"finding": key[0], "input": key[1], "base": item["base"], "tip": item["tip"]},
                    _fails(item, case["expect"], "tip")))
    for one in findings:
        for case in doc["cases"]:
            if case["finding"] == one and case["kind"] == "report" \
                    and (one, case["input"]) not in seen:
                raise _not_run(_short(case["input"]), f"the reported case of {one} is not in "
                               "`checks`")
        if not any((one, c["input"]) in seen for c in guards(doc, one)):
            raise _not_run(one, "no sibling on the other side of the report is in `checks`, for "
                           "the finding")
    return out


def counted(doc: dict) -> tuple[int, str]:
    """`(round, state)` of the repair: how many reviews had a defect, and what the last one left."""
    rounds, seen, stopped = doc["rounds"], set(), False
    for one in rounds:
        here = {f for d in one["defects"] for f in d["files"]}
        stopped = stopped or bool(here & seen)
        seen |= here
    bad = sum(bool(one["defects"]) for one in rounds)
    if stopped:
        return bad, "stopped"
    if not rounds:
        return bad, "open"
    if rounds[-1]["defects"]:
        return bad, "defect"
    return bad, "clean" if rounds[-1]["digest"] == digest(doc) else "open"


def reviewed_head(doc: dict) -> str | None:
    return doc["rounds"][-1]["head"] if doc["rounds"] else None


def fixed(doc: dict) -> int:
    """How many defects the reviews before the last one found."""
    return sum(len(one["defects"]) for one in doc["rounds"][:-1])


def add_round(doc: dict, given: dict, findings: list[str], held: dict[str, list[str]],
              date: str) -> tuple[dict, dict]:
    """`(doc, said)` after one review of the head the branch is at. `said` holds `already` (the same
    file again), `known` (a clean head reviewed again with nothing new), the `defects` that counted
    and `register`, the inputs that fail on the base too and are of no finding here."""
    _, state = counted(doc)
    last = doc["rounds"][-1] if doc["rounds"] else None
    sent, cases = _digest(given), digest(doc)
    if last and last["file"] == sent and last["digest"] == cases:
        return doc, {"already": True, "known": False, "defects": last["defects"], "register": []}
    refuse_stopped(state)
    if last and last["defects"] and last["head"] == given["head"]:
        raise refuse("sp-repair-unfixed", f"the head {given['head'][:9]} was reviewed and has a "
                     "defect: fix it in a new commit, with its cases, before another review")
    refuse_incomplete(incomplete(doc, findings))
    inputs = [_input(item, findings) for item in given["inputs"]]
    checks = _checked(given, doc, findings)
    defects = [{"input": i["input"], "of": i["of"],
                "files": _place((i.get("where") or {}).get("path"), i["of"], held)}
               for i, bad in inputs if bad]
    defects += [{"input": c["input"], "of": c["finding"], "files": held[c["finding"]]}
                for c, bad in checks if bad]
    register = [i["input"] for i, bad in inputs
                if not bad and "tip" in i and _fails(i, i["expect"], "tip")]
    said = {"already": False, "known": False, "defects": defects, "register": register}
    if state == "clean" and last["head"] == given["head"] and not defects:
        return doc, {**said, "known": True}
    new = {"head": given["head"], "date": date, "reviewer": given["reviewer"], "digest": cases,
           "file": sent, "inputs": [i for i, _ in inputs], "checks": [c for c, _ in checks],
           "defects": defects}
    return {**doc, "rounds": [*doc["rounds"], new]}, said


def refuse_stopped(state: str) -> None:
    if state == "stopped":
        raise refuse("sp-repair-state", "the repair is stopped: a second defect was found in one "
                     "place, so its findings go to a full spec that reviews the design",
                     state=state)


# -- the record -------------------------------------------------------------------- #
def record(review: str, findings: list[str], doc: dict, date: str) -> dict:
    """The `repair` record, as the frontmatter keeps it."""
    count, state = counted(doc)
    return {"review": review, "findings": " ".join(findings), "round": str(count), "state": state,
            "date": date}


def held_by(frontmatter: dict) -> dict | None:
    """The `repair` record of a document with its findings as a list, or None."""
    held = frontmatter.get("repair")
    if not isinstance(held, dict):
        return None
    return {**held, "findings": str(held.get("findings") or "").split()}


def problems(held: dict, doc: dict | None) -> list[str]:
    """What is wrong between the record and the artifact, for who judges the repair."""
    if doc is None:
        return [f"`{ARTIFACT}` cannot be read"]
    if doc["base"] is None:
        return [f"there is no `{ARTIFACT}`: no case was written"]
    count, state = counted(doc)
    out = [f"{p['finding'] or 'the repair'}: {p['problem']}"
           for p in incomplete(doc, held["findings"])]
    if (str(held.get("round")), held.get("state")) != (str(count), state):
        out.append(f"the record says {held.get('state')}, round {held.get('round')}, and "
                   f"`{ARTIFACT}` gives {state}, round {count}")
    return out


def shown(held: dict, doc: dict | None) -> dict:
    """The `repair` block of `status`: the record, the cases by finding and side, their tests, the
    commit last reviewed and what is wrong."""
    cases = doc["cases"] if doc else []
    return {"review": held.get("review"), "findings": held["findings"], "state": held.get("state"),
            "round": int(held["round"]) if str(held.get("round")).isdigit() else None,
            "cases": {one: {side: sum(c["finding"] == one and c["side"] == side for c in cases)
                            for side in SIDES} for one in held["findings"]},
            "tests": sorted({c["test"] for c in cases}),
            "reviewed": reviewed_head(doc) if doc else None, "problems": problems(held, doc)}
