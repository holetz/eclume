import sys, traceback
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4
import pytest
from sqlalchemy import text, delete
from sqlalchemy.ext.asyncio import create_async_engine
import repo_pairs as rp
from eclume_server import accounts, agenda_types, audio_retention, dispatch, operations, recordings, splits, worker
from eclume_server.auth import Principal
from eclume_server.context import AppContext
from eclume_server.db import tables as t
from eclume_server.db.session import system_tx, user_tx
from eclume_server.routes import admin as admin_routes, admin_settings, agent, collections, tags, uploads
from eclume_server.routes import agenda_types as type_routes, recordings as rr
from eclume_server.settings_admin import AdminSettingsPatch
from eclume_server_testing.api import upload_file, audio_bytes
from eclume_server_testing.harness import run
from eclume_server_testing.writer_pairs import install, watching, steps_of, _held_with

def test_names(services):
    names="agenda_types_owner_id_name_key agent_messages_skill_id_fkey agent_skills_owner_id_name_key default_agenda_types_name_key dictation_templates_shortcut_idx people_email_idx recordings_agenda_type_fk recordings_owner_id_content_hash_key speakers_person_fk summary_chat_messages_open_idx tags_owner_name_idx uploads_in_progress_idx users_email_idx pairing_codes_pending_idx".split()
    async def go(c):
        return {r[0] for r in await c.execute(text("select conname from pg_constraint union select indexname from pg_indexes"))}
    have=run(services.sql(go)); print("MISSING NAMES", [n for n in names if n not in have])

def test_pairs(as_user, make_user, admin, services, monkeypatch, tmp_path):
    account=make_user(); api=as_user(account)
    scene=rp._scene(account, api, admin, services, tmp_path)
    async def prep(c):
        await c.execute(text("update uploads set created_at=now()-interval '40 days' where recording_id=:r"),{"r":scene.again})
        await c.execute(text("insert into sessions(token_hash,csrf_token,user_id,expires_at) values('x','y',:u,now()-interval '3 days')"),{"u":account.user_id})
        await c.execute(text("update users set audio_retention_days=1 where id=:u"),{"u":account.user_id})
        return (await c.execute(text("select content_hash from recordings where id=:i"),{"i":scene.low})).scalar_one()
    sha=run(services.sql(prep)).removeprefix("sha256:")
    install(monkeypatch)
    for m in (recordings, rr): monkeypatch.setattr(m,"render",AsyncMock(return_value=[{}]))
    monkeypatch.setattr(accounts,"new_password_hash",AsyncMock(return_value="x"))
    monkeypatch.setattr(dispatch,"enqueue",AsyncMock())
    monkeypatch.setattr(uploads,"upload_json",lambda *a,**k:{})
    monkeypatch.setattr(uploads,"_part_url",lambda *a,**k:{})
    async def go():
        stored={"server_settings":{"enable_indexscan":"off","enable_indexonlyscan":"off"}}
        engine=create_async_engine(services.settings.database_url,connect_args=stored)
        storage=AsyncMock(); storage.read_json.side_effect=rp._stored; storage.create_multipart.return_value="mp"
        q=AsyncMock(); q.raw_progress.return_value={}
        ctx=AppContext(services.settings,engine,storage,q)
        owner,low,ids=scene.owner,scene.low,scene.ids
        me=Principal(owner,"session",("*",))
        base=rp._writers(scene,ctx)
        def sysw(f,*a):
            async def w():
                async with system_tx(engine) as c: await f(c,*a)
            return w
        def usrw(f,*a,**k):
            async def w():
                async with user_tx(engine,owner) as c: await f(c,*a,**k)
            return w
        def up(h): return uploads.UploadCreate(filename="z.ogg",content_type="audio/ogg",size_bytes=300,sha256=h,markers=[{"client_id":str(uuid4()),"at_ms":1}])
        async def finish_dup():
            async with user_tx(engine,owner) as c:
                row=await uploads._get_upload(c,ids["upload"],lock=True); await uploads._finish(c,row,me,sha)
        async def old_purge(c): await c.execute(delete(t.users).where(t.users.c.id==owner))
        def patch(**b): return lambda: rr.update_recording(low, rr.RecordingPatch(**b), me, ctx)
        mine={
         "cron purge_expired": sysw(worker.purge_stale_rows),
         "cron purge_audio": lambda: audio_retention._purge_one(engine,low,datetime.now(UTC)),
         "request split": lambda: splits.request_split(ctx,owner,low,60000,discard_after=False),
         "cancel": lambda: recordings.cancel_transcription(ctx,owner,scene.arriving),
         "new upload": lambda: uploads.create_upload(up("0"*64),SimpleNamespace(),SimpleNamespace(),me,ctx),
         "dup upload": lambda: uploads.create_upload(up(sha),SimpleNamespace(),SimpleNamespace(),me,ctx),
         "finish dup upload": finish_dup,
         "abort upload": lambda: uploads.abort_upload(ids["upload"],me,ctx),
         "voices off": lambda: admin_settings.update_admin_settings(AdminSettingsPatch(voice_identification={"enabled":False}),SimpleNamespace(admin_id=None),ctx),
         "deactivate": lambda: admin_routes.update_user(owner,admin_routes.UserPatch(active=False),ctx),
         "change password": lambda: accounts.change_password(engine,owner,"x"*14,keep_session=None,revoke_tokens=True),
         "type tags": lambda: type_routes.update_agenda_type(ids["type_2"],agenda_types.AgendaTypePatch(default_tags=["brand new"]),me,ctx),
         "dispatch": lambda: dispatch.next_for(engine,AsyncMock(),owner),
         "delete chat": lambda: agent.remove_session(ids["chat_2"],me,ctx),
         "agent collections": usrw(operations.edit_collections,low,add=[ids["collection_2"]],remove=[]),
         "patch collections": patch(collection_ids=[ids["collection_2"]]),
         "patch all": patch(recorded_at=rp._at(30),tags=["one","zz"],title="T",agenda_type_id=ids["type_2"],collection_ids=[ids["collection_2"]]),
        }
        ref={"PRE-809 account delete": sysw(old_purge)}
        steps={}
        for n,w in {**base,**mine,**ref}.items():
            try:
                steps[n]=await steps_of(w)
                if not steps[n]: print("NOSTEPS",n)
            except BaseException as e: print("SCENE",n,repr(e)[:300])
        print("CRON", [s.sql for s in steps.get("cron purge_expired",[])]); print("DEL",[s.sql for s in steps["delete the account"]])
        watch=await watching(engine)
        allw={**base,**mine}
        done=set(); tried=0
        async def pair(a,b):
            for h,o in dict.fromkeys([(a,b),(b,a)]):
                try:
                    m=await _held_with(watch,allw[h],steps[h],allw[o])
                    for s in m.stuck: print("DEADLOCK",h,"held after",repr(s.sql),"AND",o)
                except BaseException as e: print("ERR",h,o,repr(e)[:200])
        try:
            for a in mine:
                for b in allw:
                    if steps.get(a) and steps.get(b) and frozenset((a,b)) not in done:
                        done.add(frozenset((a,b))); tried+=1; await pair(a,b)
            allw.update(ref)
            print("-- reference, account deletion as before 809"); await pair("cron purge_expired","PRE-809 account delete")
            print("PAIRS",tried)
        finally:
            await watch.close(); await engine.dispose()
    run(go())

def test_collection_left_behind(as_user, make_user, services, client, monkeypatch):
    acc=make_user(); api=as_user(acc); me=Principal(acc.user_id,"session",("*",)); ctx=client.app.state.ctx
    rec=upload_file(api,audio_bytes(300,"q"))["id"]
    new=lambda n: api.post("/api/v1/collections",json={"name":n}).json()["id"]
    a,b=new("A"),new("B")
    orig=rr.check_collections
    async def then_deleted(conn,wanted):
        await orig(conn,wanted)
        await collections.delete_collection(UUID(a),me,ctx)
    monkeypatch.setattr(rr,"check_collections",then_deleted)
    r=api.patch(f"/api/v1/recordings/{rec}",json={"collection_ids":[a]})
    monkeypatch.setattr(rr,"check_collections",orig)
    print("PATCH while deleted",r.status_code, "collection now", [c["name"] for c in api.get("/api/v1/collections").json()["items"]])
    left=api.get(f"/api/v1/recordings/{rec}").json()["collection_ids"]
    print("LEFT", left==[a], left)
    r=api.patch(f"/api/v1/recordings/{rec}",json={"collection_ids":[*left,b]})
    print("NEXT EDIT",r.status_code,r.text[:300])

def test_tag_left_behind(as_user, make_user, services, client, monkeypatch):
    acc=make_user(); api=as_user(acc); me=Principal(acc.user_id,"session",("*",)); ctx=client.app.state.ctx
    rec=upload_file(api,audio_bytes(300,"q2"))["id"]
    tag=api.post("/api/v1/tags",json={"name":"gone"}).json()["id"]
    orig=rr.adopt
    async def then(*a,**k):
        v=await orig(*a,**k); await tags.delete_tag(UUID(tag),me,ctx); return v
    monkeypatch.setattr(rr,"adopt",then)
    r=api.patch(f"/api/v1/recordings/{rec}",json={"tags":["gone"]})
    print("TAG PATCH",r.status_code,"catalog",[x["name"] for x in api.get("/api/v1/tags").json()["items"]],"recording",api.get(f"/api/v1/recordings/{rec}").json()["tags"])
