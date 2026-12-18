"""提交/发布协议：取消、失败、作用域与故障关闭。"""

import asyncio

import pytest

from melonclaw.repository.resource_versions import ResourceVersions, resource_change


class Writer:
    def __init__(self):
        self.resource_versions = ResourceVersions()
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.committed = False

    @resource_change
    async def save(self, impact, user_id, fail=False):
        impact.user(user_id)
        self.entered.set()
        await self.release.wait()
        if fail:
            raise ValueError("rollback")
        self.committed = True


class ScopedWriter:
    def __init__(self):
        self.resource_versions = ResourceVersions()

    @resource_change
    async def save(self, impact, scope, owner):
        impact.owner(scope, owner)
        return {"scope": scope, "owner": owner}

    @resource_change
    async def save_payload(self, impact, change):
        impact.row(change)
        return change


def test_cancelled_caller_still_finishes_commit_and_publication():
    async def run():
        writer = Writer()
        job = asyncio.create_task(writer.save("alice"))
        await writer.entered.wait()
        reader = asyncio.create_task(writer.resource_versions.read("alice"))
        await asyncio.sleep(0)
        assert not reader.done()
        job.cancel()
        writer.release.set()
        with pytest.raises(asyncio.CancelledError):
            await job
        assert writer.committed and await reader == (0, 1)
        assert await writer.resource_versions.read("bob") == (0, 0)

    asyncio.run(run())


def test_rollback_conservatively_invalidates_without_claiming_commit():
    async def run():
        writer = Writer()
        writer.release.set()
        with pytest.raises(ValueError):
            await writer.save("alice", fail=True)
        assert not writer.committed
        assert await writer.resource_versions.read("alice") == (0, 1)

    asyncio.run(run())


def test_publication_failure_blocks_cache_reads(monkeypatch):
    async def run():
        writer = Writer()
        writer.release.set()

        def fail(*args):
            raise RuntimeError("publish failed")

        monkeypatch.setattr(writer.resource_versions, "publish", fail)
        with pytest.raises(RuntimeError):
            await writer.save("alice")
        assert writer.committed
        with pytest.raises(RuntimeError, match="重启"):
            await writer.resource_versions.read("alice")

    asyncio.run(run())


def test_resource_write_publishes_global_and_only_affected_user_versions():
    async def run():
        writer = ScopedWriter()
        await writer.save("global", "admin")
        assert await writer.resource_versions.read("alice") == (1, 0)
        assert await writer.resource_versions.read("bob") == (1, 0)

        await writer.save("user", "alice")
        assert await writer.resource_versions.read("alice") == (1, 1)
        assert await writer.resource_versions.read("bob") == (1, 0)

        await writer.save_payload({"scope": "global", "created_by": "admin"})
        assert await writer.resource_versions.read("alice") == (2, 1)

        await writer.save_payload({"scope": "user", "owner_user_id": "bob", "created_by": "admin"})
        assert await writer.resource_versions.read("alice") == (2, 1)
        assert await writer.resource_versions.read("bob") == (2, 1)

    asyncio.run(run())


def test_declaration_does_not_inspect_method_or_arguments(monkeypatch):
    import inspect
    monkeypatch.setattr(inspect, "signature", lambda *args: pytest.fail("dynamic lookup"))
    @resource_change
    async def write(self, impact):
        impact.global_change()
        return 1

    assert asyncio.run(write(Writer())) == 1


def test_cancel_during_postgres_write_still_publishes_before_reader():
    from isolated_postgres import isolated_engine
    from sqlalchemy import text

    class DatabaseWriter(Writer):
        @resource_change
        async def write(self, impact, engine):
            impact.user("alice")
            async with engine.begin() as conn:
                await conn.execute(text("create table version_barrier (id integer)"))
                self.entered.set()
                await self.release.wait()

    async def run():
        async with isolated_engine() as engine:
            writer = DatabaseWriter()
            task = asyncio.create_task(writer.write(engine))
            await asyncio.wait_for(writer.entered.wait(), 5)
            reader = asyncio.create_task(writer.resource_versions.read("alice"))
            for _ in range(2):
                task.cancel()
                await asyncio.sleep(0)
                assert not reader.done()
            writer.release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert await reader == (0, 1)
            async with engine.connect() as conn:
                assert await conn.scalar(text("select count(*) from version_barrier")) == 0

    asyncio.run(run())
