"""Conductor's sweep for 869 (throwaway): the edit held before each of its statements while the deletion runs, and the reverse."""
from __future__ import annotations
import asyncio, threading, time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace as NS
from uuid import uuid4
import pytest
from sqlalchemy.ext.asyncio import AsyncConnection
from eclume_server.accounts import purge_user
from eclume_server_testing.api import agenda_types
from eclume_server_testing.fakes import transcribed
from eclume_server_testing.harness import run
from eclume_server_testing.overlap import finished_or_blocked
from eclume_server_testing.tracks import RECORDED_AT

V = "/api/v1"
class Step:
    """Holds the nth execute of the first request."""
    def __init__(self, mp, n):
        self.n, self.count, self.reached, self.release, self.sql = n, 0, threading.Event(), threading.Event(), ""
        original = AsyncConnection.execute
        async def execute(conn, statement, *a, **k):
            if not self.reached.is_set():
                self.count += 1
                if self.count == self.n:
                    self.sql = " ".join(str(statement).split())[:110]
                    self.reached.set()
                    assert await asyncio.to_thread(self.release.wait, 30)
            return await original(conn, statement, *a, **k)
        mp.setattr(AsyncConnection, "execute", execute)

def env(as_user, make_user, services):
    account = make_user(); api = as_user(account)
    rec = transcribed(api, services.settings)
    e = NS(account=account, api=api, rec=rec["id"], tr=rec["transcript_id"])
    fields = api.get(f"{V}/fields").json()["items"]
    e.title = next(f["id"] for f in fields if f.get("builtin") and "tulo" in f["name"] or f["name"] == "Title")
    e.tags = next(f["id"] for f in fields if f["name"] == "Tags")
    e.field = api.post(f"{V}/fields", json={"name": "F", "kind": "text"}).json()["id"]
    e.type = api.post(f"{V}/agenda-types", json={"name": "Mine"}).json()["id"]
    e.col = api.post(f"{V}/collections", json={"name": "Col"}).json()["id"]
    e.person = api.post(f"{V}/people", json={"name": "Pat"}).json()["id"]
    e.tag = api.post(f"{V}/tags", json={"name": "old"}).json()["id"]
    e.marker = api.post(f"{V}/recordings/{e.rec}/markers", json={"markers": [{"client_id": str(uuid4()), "at_ms": 5}]}).json()["items"][0]["id"]
    api.put(f"{V}/recordings/{e.rec}/summary", json={"content_md": "# A", "base_version": 0})
    t = api.get(f"{V}/transcripts/{e.tr}").json()
    e.seg = t["segments"][0]["id"]; e.sp = t["speakers"][0]["id"]; e.sp2 = t["speakers"][1]["id"]
    return e

R = lambda e: f"{V}/recordings/{e.rec}"
EDITS = {
 "rec title": lambda e: e.api.patch(R(e), json={"title": "T"}),
 "rec new tag": lambda e: e.api.patch(R(e), json={"tags": ["new"]}),
 "rec tag+date": lambda e: e.api.patch(R(e), json={"tags": ["new", "old"], "recorded_at": RECORDED_AT}),
 "rec type": lambda e: e.api.patch(R(e), json={"agenda_type_id": e.type}),
 "rec collection": lambda e: e.api.patch(R(e), json={"collection_ids": [e.col]}),
 "field title": lambda e: e.api.put(f"{R(e)}/fields/{e.title}", json={"value": "T"}),
 "field registered tag": lambda e: e.api.put(f"{R(e)}/fields/{e.tags}", json={"value": ["old"]}),
 "field new tag": lambda e: e.api.put(f"{R(e)}/fields/{e.tags}", json={"value": ["new"]}),
 "field value": lambda e: e.api.put(f"{R(e)}/fields/{e.field}", json={"value": "x"}),
 "fields accept": lambda e: e.api.post(f"{R(e)}/fields/accept"),
 "marker add": lambda e: e.api.post(f"{R(e)}/markers", json={"markers": [{"client_id": str(uuid4()), "at_ms": 9}]}),
 "marker note": lambda e: e.api.patch(f"{V}/markers/{e.marker}", json={"note": "n"}),
 "summary edit": lambda e: e.api.put(f"{R(e)}/summary", json={"content_md": "# B", "base_version": 1}),
 "speaker person": lambda e: e.api.patch(f"{V}/transcripts/{e.tr}/speakers/{e.sp}", json={"person_id": e.person}),
 "speakers merge": lambda e: e.api.post(f"{V}/transcripts/{e.tr}/speakers/merge", json={"source_speaker_ids": [e.sp2], "target_speaker_id": e.sp}),
 "segment text": lambda e: e.api.patch(f"{V}/transcripts/{e.tr}/segments/{e.seg}", json={"text": "oi"}),
 "retranscribe": lambda e: e.api.post(f"{R(e)}/retranscribe"),
 "naming off": lambda e: e.api.patch(f"{V}/me/speaker-naming", json={"required": False}),
 "tag assignment": lambda e: e.api.patch(f"{V}/me/tag-assignment", json={"auto_fill": False, "mode": "fixed"}),
 "type name": lambda e: e.api.patch(f"{V}/agenda-types/{e.type}", json={"name": "N"}),
 "type new tag": lambda e: e.api.patch(f"{V}/agenda-types/{e.type}", json={"default_tags": ["new"]}),
 "type create tag": lambda e: e.api.post(f"{V}/agenda-types", json={"name": "Other", "default_tags": ["new"]}),
 "field edit": lambda e: e.api.patch(f"{V}/fields/{e.field}", json={"name": "G"}),
 "field kind": lambda e: e.api.patch(f"{V}/fields/{e.field}", json={"kind": "number"}),
 "field create": lambda e: e.api.post(f"{V}/fields", json={"name": "H", "kind": "text"}),
 "tag rename": lambda e: e.api.patch(f"{V}/tags/{e.tag}", json={"name": "renamed"}),
 "tag create": lambda e: e.api.post(f"{V}/tags", json={"name": "fresh"}),
 "col name": lambda e: e.api.patch(f"{V}/collections/{e.col}", json={"name": "N"}),
 "col text": lambda e: e.api.patch(f"{V}/collections/{e.col}", json={"description": "d"}),
 "col create": lambda e: e.api.post(f"{V}/collections", json={"name": "C2"}),
 "person name": lambda e: e.api.patch(f"{V}/people/{e.person}", json={"name": "Q"}),
 "person notes": lambda e: e.api.patch(f"{V}/people/{e.person}", json={"notes": "d"}),
 "person create": lambda e: e.api.post(f"{V}/people", json={"name": "New"}),
}
OF_REC = {k for k in EDITS if k.startswith(("rec ", "field title", "field registered", "field new", "field value", "fields", "marker", "summary", "speaker", "segment", "retrans", "naming"))}
OWN = {"type name": "agenda-types/{0.type}", "type new tag": "agenda-types/{0.type}", "rec type": "agenda-types/{0.type}", "field edit": "fields/{0.field}",
       "field kind": "fields/{0.field}", "field value": "fields/{0.field}", "tag rename": "tags/{0.tag}", "field registered tag": "tags/{0.tag}", "col name": "collections/{0.col}",
       "col text": "collections/{0.col}", "rec collection": "collections/{0.col}", "person name": "people/{0.person}", "person notes": "people/{0.person}",
       "speaker person": "people/{0.person}", "marker note": "markers/{0.marker}", "summary edit": "recordings/{0.rec}/summary"}
CASES = [(k, d) for k in EDITS for d in ("account", "recording", "own") if d == "account" or (d == "recording" and k in OF_REC) or (d == "own" and k in OWN)]

@pytest.mark.parametrize("order", ["edit held", "deletion held"])
@pytest.mark.parametrize(("name", "gone"), CASES, ids=[f"{a}-{b}".replace(" ", "_") for a, b in CASES])
def test_sweep(as_user, make_user, services, name, gone, order):
    bad, seen, steps = [], {}, 0
    for n in range(1, 45):
        e = env(as_user, make_user, services)
        if name == "naming off":
            e.api.patch(f"{V}/me/speaker-naming", json={"required": True})
            from eclume_server_testing.tracks import execute_sql
            execute_sql(services, "UPDATE transcripts SET updated_at = now() WHERE id = :i", i=e.tr)
        edit = lambda: EDITS[name](e)
        def delete():
            if gone == "account":
                run(services.sql(lambda conn: purge_user(conn, e.account.user_id))); return NS(status_code=204, text="")
            return e.api.delete(f"{V}/" + (f"recordings/{e.rec}" if gone == "recording" else OWN[name].format(e)))
        held, other = (edit, delete) if order == "edit held" else (delete, edit)
        with pytest.MonkeyPatch.context() as mp, ThreadPoolExecutor(2) as pool:
            step = Step(mp, n)
            first = pool.submit(held)
            while not step.reached.wait(0.01) and not first.done(): pass
            if not step.reached.is_set():
                assert n > 1, first.result(); steps = n - 1; break
            try:
                second = pool.submit(other); finished_or_blocked(services, second)
            finally:
                step.release.set()
            out = []
            for f in (first, second):
                try: r = f.result(40); out.append((r.status_code, r.text[:160]))
                except Exception as exc: out.append((500, f"{type(exc).__name__}: {str(exc)[:200]}"))  # noqa: BLE001
        ed, de = out if order == "edit held" else out[::-1]
        seen[ed[0], de[0]] = seen.get((ed[0], de[0]), 0) + 1
        if ed[0] not in (200, 201, 202, 204, 401, 404) or de[0] not in (204, 404): bad.append((n, step.sql, ed, de))
    print("\nSWEEP", order, "|", name, "|", gone, "| steps", steps, seen)
    for b in bad: print("  BAD", b)
    assert not bad
