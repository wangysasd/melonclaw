"""真实账户事务与 ASGI 断线屏障。"""
import asyncio
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from isolated_postgres import isolated_engine
from sqlalchemy import func, select

from melonclaw.api.app import create_app
from melonclaw.api.background_stream import close_stream_tasks
from melonclaw.api.sse import stream_response
from melonclaw.database.schema import metadata, projects
from melonclaw.repository import BusinessRepository
from melonclaw.repository.bootstrap import seed_demo_data
from melonclaw.services.accounts import AccountService


@asynccontextmanager
async def api():
    async with isolated_engine() as engine:
        async with engine.begin() as conn:
            await conn.run_sync(metadata.create_all)
        database = SimpleNamespace(engine=engine)
        await seed_demo_data(database)
        repo = BusinessRepository(database)
        service = AccountService(repo)
        await service.save_user("alice", "测试", "system", password="offline-pass")
        token = await service.login("alice", "", passwordless=True)
        app = create_app()
        app.state.chat = SimpleNamespace(storage=repo, ready=True, resources=object())
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test",
                                    headers={"Authorization": "Bearer " + token}) as client:
            yield app, client, repo


def test_eight_slow_probes_release_connections_before_io(monkeypatch):
    async def run():
        entered, release = asyncio.Queue(), asyncio.Event()

        async def probe(*args):
            entered.put_nowait(True)
            await release.wait()

        async def status():
            return {"ok": True}

        monkeypatch.setattr("melonclaw.api.routes.models.probe_unsaved_model", probe)
        async with api() as (app, client, repo):
            app.state.chat.status = status
            payload = dict(provider_key="probe", scope="user", model_name="test")
            jobs = [asyncio.create_task(client.post("/api/models/probe", json=payload)) for _ in range(8)]
            try:
                async with asyncio.timeout(3):
                    for _ in jobs:
                        await entered.get()
                    assert repo.engine.pool.checkedout() == 0
                    start = time.monotonic()
                    assert (await client.get("/api/status")).status_code == 200
                    print("unrelated_ms", round(1000 * (time.monotonic() - start), 2))
            finally:
                release.set()
                await asyncio.gather(*jobs)
            assert repo.engine.pool.checkedout() == 0
    asyncio.run(run())


def test_deleted_during_prepare_cannot_commit():
    async def run():
        async with api() as (app, client, repo):
            entered, release = asyncio.Event(), asyncio.Event()

            async def prepare(user_id, name):
                entered.set()
                await release.wait()
                return await repo.create_project(user_id, name)

            app.state.chat.create_project = prepare
            job = asyncio.create_task(client.post("/api/projects", json={"user_id": "alice", "name": "demo"}))
            try:
                await asyncio.wait_for(entered.wait(), 3)
                await repo.delete_account_user("alice")
            finally:
                release.set()
                result = await job
            assert result.status_code == 409
            async with repo.engine.connect() as conn:
                assert not await conn.scalar(select(func.count()).select_from(projects))
    asyncio.run(run())


@pytest.mark.parametrize("version", ["2.3", "2.4"])
def test_asgi_disconnect_detaches_blocked_subscription(version):
    async def run():
        async with isolated_engine() as engine:
            repo = BusinessRepository(SimpleNamespace(engine=engine))
            cid = uuid4()
            started = time.perf_counter()
            lock = await repo.try_advisory_lock(cid)
            acquired = time.perf_counter()
            first, finish, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()

            async def events():
                try:
                    yield {"type": "message_started"}
                    await finish.wait()
                    for _ in range(100):
                        yield {"type": "run_phase", "phase": "responding"}
                finally:
                    await repo.release_advisory_lock(lock, cid)
                    print("asgi", version, "pool_and_acquire_ms", round(1000*(acquired-started), 2),
                          "held_ms", round(1000*(time.perf_counter()-acquired), 2))
                    closed.set()

            async def receive():
                await first.wait()
                return {"type": "http.disconnect"}

            async def send(frame):
                if frame["type"] == "http.response.body":
                    first.set()
                    if version == "2.4":
                        raise OSError("client gone")
                    await asyncio.Future()

            from starlette.requests import ClientDisconnect
            response = stream_response(events())
            try:
                try:
                    await response({"type": "http", "asgi": {"spec_version": version}}, receive, send)
                except ClientDisconnect:
                    assert version == "2.4"
                assert not closed.is_set()
                assert await repo.try_advisory_lock(cid) is None
                finish.set()
                await asyncio.wait_for(closed.wait(), 2)
                next_lock = await repo.try_advisory_lock(cid)
                assert next_lock is not None
                await repo.release_advisory_lock(next_lock, cid)
            finally:
                await close_stream_tasks()
    asyncio.run(run())


def test_project_delete_uses_locked_exists_and_rejects_late_chat():
    from sqlalchemy import event

    from melonclaw.repository.errors import ConversationBusyError, ProjectNotFoundError

    async def run():
        async with api() as (_, _, repo):
            pid = UUID((await repo.create_project("alice", "测试"))["id"])
            cid = UUID((await repo.create_conversation("alice", pid))["id"])
            async def send():
                return await repo.create_message_pair(
                    cid, "alice", pid, str(uuid4()), "测试", attachment_ids=[], model_id="offline",
                    model_provider="local", model_name="local", model_display_name="测试",
                    model_supports_image=False, max_attachment_count=1, max_total_bytes=100,
                )
            await send()
            statements = []
            def count(conn, cursor, statement, *args):
                statements.append(statement)
            event.listen(repo.engine.sync_engine, "before_cursor_execute", count)
            with pytest.raises(ConversationBusyError):
                await repo.update_project(pid, "alice", delete=True)
            event.remove(repo.engine.sync_engine, "before_cursor_execute", count)
            assert len(statements) == 2
            assert "FOR UPDATE" in statements[0] and "EXISTS" in statements[1]
            assert await repo.converge_stale_pending_messages() == 1
            assert (await repo.reconciliation_candidates())[0]["conversation_id"] == cid
            await repo.update_project(pid, "alice", delete=True)
            with pytest.raises(ProjectNotFoundError):
                await send()
    asyncio.run(run())


def test_headers_disconnect_closes_unstarted_source_and_releases_lock_once():
    from starlette.requests import ClientDisconnect

    async def run():
        async with isolated_engine() as engine:
            repo = BusinessRepository(SimpleNamespace(engine=engine))
            cid = uuid4()
            lock = await repo.try_advisory_lock(cid)
            order = []

            class Source:
                def __aiter__(self):
                    return self

                async def __anext__(self):
                    raise AssertionError("unexpected start")

                async def aclose(self):
                    order.append("close")

            async def release():
                order.append("release")
                await repo.release_advisory_lock(lock, cid)

            async def send(frame):
                assert frame["type"] == "http.response.start"
                raise OSError("gone")

            response = stream_response(Source(), on_close=release)
            with pytest.raises(ClientDisconnect):
                await response({"type": "http", "asgi": {"spec_version": "2.4"}}, None, send)
            await response.body_iterator.aclose()
            assert order == ["close", "release"]
            assert engine.pool.checkedout() == 0

    asyncio.run(run())
