"""针对保留历史数据的数据库增量更新测试。"""

import asyncio
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from melonclaw.core.passwords import verify_password
from melonclaw.database.connection import normalize_async_database_url
from melonclaw.database.update_runner import apply_schema_updates


@pytest.mark.skipif(
    not os.getenv("MELONCLAW_TEST_DATABASE_URL"),
    reason="需要隔离 PostgreSQL 测试连接",
)
def test_account_update_preserves_existing_rows_and_is_repeatable(monkeypatch):
    from melonclaw.database import update_runner
    monkeypatch.setattr(update_runner, "UPDATES", tuple(u for u in update_runner.UPDATES if u.update_id == "20261006_account_management"))
    async def run():
        url = normalize_async_database_url(os.environ["MELONCLAW_TEST_DATABASE_URL"])
        schema = "test_db_update_" + uuid4().hex
        control = create_async_engine(url)
        async with control.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        engine = create_async_engine(
            url, connect_args={"server_settings": {"search_path": f"{schema},public"}}
        )
        database = SimpleNamespace(engine=engine)
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    text(
                        "CREATE TABLE tenants ("
                        "tenant_id VARCHAR(64) PRIMARY KEY, "
                        "tenant_name_zh VARCHAR(5) NOT NULL UNIQUE, "
                        "created_at TIMESTAMPTZ NOT NULL)"
                    )
                )
                await connection.execute(
                    text(
                        "CREATE TABLE users ("
                        "user_id VARCHAR(64) PRIMARY KEY, "
                        "tenant_id VARCHAR(64) NOT NULL REFERENCES tenants(tenant_id), "
                        "user_name_zh VARCHAR(3) NOT NULL, "
                        "tenant_role VARCHAR(32) NOT NULL DEFAULT 'member', "
                        "tenant_status VARCHAR(16) NOT NULL DEFAULT 'active', "
                        "created_at TIMESTAMPTZ NOT NULL)"
                    )
                )
                await connection.execute(
                    text(
                        "INSERT INTO tenants VALUES "
                        "('system', '系统', now()), ('team', '团队', now())"
                    )
                )
                await connection.execute(
                    text(
                        "INSERT INTO users "
                        "(user_id, tenant_id, user_name_zh, tenant_role, created_at) "
                        "VALUES ('admin', 'system', '管理员', 'owner', now()), "
                        "('alice', 'team', '小王', 'member', now())"
                    )
                )

            applied = await apply_schema_updates(database)
            assert applied == ("20261006_account_management",)
            assert await apply_schema_updates(database) == ()

            async with engine.begin() as connection:
                await connection.execute(
                    text(
                        "UPDATE tenants SET tenant_name_zh = '扩展租户名称' "
                        "WHERE tenant_id = 'team'"
                    )
                )
                await connection.execute(
                    text(
                        "UPDATE users SET user_name_zh = '扩展后的用户名称' "
                        "WHERE user_id = 'alice'"
                    )
                )
            async with engine.connect() as connection:
                tenant_rows = (
                    await connection.execute(
                        text(
                            "SELECT tenant_id, tenant_name_zh, enabled, updated_at "
                            "FROM tenants ORDER BY tenant_id"
                        )
                    )
                ).all()
                users = (
                    await connection.execute(
                        text(
                            "SELECT user_id, user_name_zh, tenant_id, password_hash "
                            "FROM users ORDER BY user_id"
                        )
                    )
                ).all()
                sessions_exists = (
                    await connection.execute(
                        text("SELECT to_regclass('auth_sessions')")
                    )
                ).scalar_one()
                assert len(tenant_rows) == 2
                assert all(row.enabled and row.updated_at for row in tenant_rows)
                assert [(row.user_id, row.tenant_id) for row in users] == [
                    ("admin", "system"),
                    ("alice", "team"),
                ]
                assert len(next(row.tenant_name_zh for row in tenant_rows if row.tenant_id == "team")) > 5
                assert len(next(row.user_name_zh for row in users if row.user_id == "alice")) > 3
                assert all(len(row.user_name_zh) > 0 for row in users)
                assert verify_password(
                    "admin", next(row.password_hash for row in users if row.user_id == "admin")
                )
                assert sessions_exists is not None
                assert await connection.scalar(
                    text(
                        "SELECT COUNT(*) FROM melonclaw_schema_updates "
                        "WHERE update_id = '20261006_account_management'"
                    )
                ) == 1
        finally:
            await engine.dispose()
            async with control.begin() as connection:
                await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await control.dispose()

    asyncio.run(run())


@pytest.mark.skipif(not os.getenv("MELONCLAW_TEST_DATABASE_URL"), reason="需要隔离 PostgreSQL")
def test_genui_upgrade_is_atomic_serialized_and_preserves_old_messages(monkeypatch):
    from melonclaw.database import update_runner
    from melonclaw.database.updates import SchemaUpdate

    migration = next(u for u in update_runner.UPDATES if u.update_id == "20261211_chat_message_ui_specs")

    async def fail_after_ddl(connection):
        raise RuntimeError("rollback probe")

    async def run():
        url = normalize_async_database_url(os.environ["MELONCLAW_TEST_DATABASE_URL"])
        schema = "test_ui_upgrade_" + uuid4().hex
        control = create_async_engine(url)
        engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
        db = SimpleNamespace(engine=engine)
        try:
            async with control.begin() as conn:
                await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            async with engine.begin() as conn:
                for table in ("tenants", "users", "chat_messages"):
                    await conn.execute(text(f"CREATE TABLE {table} (content text)"))
                await conn.execute(text("INSERT INTO chat_messages VALUES ('旧消息')"))
            monkeypatch.setattr(update_runner, "UPDATES", (migration, SchemaUpdate("zz", "probe", fail_after_ddl)))
            with pytest.raises(RuntimeError, match="rollback probe"):
                await apply_schema_updates(db)
            async with engine.connect() as conn:
                assert await conn.scalar(text("SELECT to_regclass('melonclaw_schema_updates')")) is None
                assert (await conn.execute(text("SELECT * FROM chat_messages"))).one() == ("旧消息",)
            monkeypatch.setattr(update_runner, "UPDATES", (migration,))
            results = await asyncio.gather(apply_schema_updates(db), apply_schema_updates(db))
            assert sorted(results) == [(), (migration.update_id,)]
            assert await apply_schema_updates(db) == ()
            async with engine.begin() as conn:
                await migration.upgrade(conn)
                assert (await conn.execute(text("SELECT * FROM chat_messages"))).one() == ("旧消息", [])
                assert (await conn.execute(text(
                    "SELECT data_type, is_nullable FROM information_schema.columns WHERE table_schema=current_schema() "
                    "AND table_name='chat_messages' AND column_name='ui_specs'"
                ))).one() == ("jsonb", "NO")
        finally:
            await engine.dispose()
            async with control.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            await control.dispose()
    asyncio.run(run())
