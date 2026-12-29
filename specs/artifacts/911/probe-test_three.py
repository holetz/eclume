import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from eclume_server import recordings
from eclume_server.auth import Principal
from eclume_server.context import AppContext
from eclume_server.routes import recordings as rr, tags
from eclume_server_testing.api import upload_file, audio_bytes
from eclume_server_testing.harness import run

def test_three(as_user, make_user, services, monkeypatch):
    acc=make_user(); api=as_user(acc); me=Principal(acc.user_id,"session",("*",))
    rec=UUID(upload_file(api,audio_bytes(300,"t3"))["id"])
    tag=UUID(api.post("/api/v1/tags",json={"name":"gone"}).json()["id"])
    for m in (recordings, rr): monkeypatch.setattr(m,"render",AsyncMock(return_value=[{}]))
    async def go():
        engine=create_async_engine(services.settings.database_url)
        ctx=AppContext(services.settings,engine,AsyncMock(),AsyncMock())
        monkeypatch.setattr(rr,"resume_chains",AsyncMock()); monkeypatch.setattr(recordings,"resume_chains",AsyncMock())
        adopt, visible = rr.adopt, rr.get_visible
        other=[]
        async def adopt_then(*a,**k):
            v=await adopt(*a,**k); await tags.delete_tag(tag,me,ctx); print("1 tag deleted, committed"); return v
        async def visible_then(conn,rid):
            v=await visible(conn,rid)
            if not other:
                other.append(asyncio.create_task(recordings.delete_recording_of(ctx,acc.user_id,rec)))
                async with engine.connect() as w:
                    for _ in range(500):
                        n=(await w.execute(text("select count(*) from pg_stat_activity where datname=current_database() and wait_event_type='Lock'"))).scalar()
                        await w.rollback()
                        if n: break
                        await asyncio.sleep(.01)
                print("2 the deletion holds the account and waits for the recording:",n)
            return v
        monkeypatch.setattr(rr,"adopt",adopt_then); monkeypatch.setattr(rr,"get_visible",visible_then)
        try: print("PATCH ->",await rr.update_recording(rec,rr.RecordingPatch(tags=["gone"]),me,ctx))
        except BaseException as e: print("PATCH ->",repr(e)[:260])
        for r in await asyncio.gather(*other,return_exceptions=True): print("DELETE ->",repr(r)[:260])
        await engine.dispose()
    run(go())
