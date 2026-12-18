"""离线手册的可执行演练。仅在测试库生成源、恢复和目标，绝不接受外部源名称。"""
import asyncio
import os
import shutil
import subprocess
from functools import partial
from uuid import uuid4

import httpx
import pytest
from isolated_postgres import isolated_engine
from sms_fakes import FakeSms, sms_settings
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from melonclaw.api.app import create_app
from melonclaw.core.passwords import hash_password
from melonclaw.core.phone import phone_digest
from melonclaw.database import (
    Database,
    DatabaseSchemaError,
    open_checkpoint_pool,
    open_memory_store,
)
from melonclaw.database.constants import BUSINESS_TABLES, CHECKPOINT_TABLES, STORE_TABLES
from melonclaw.database.schema import metadata
from melonclaw.database.update_runner import UPDATES, apply_schema_updates
from melonclaw.main_db_init import setup_framework
from melonclaw.repository import BusinessRepository, seed_demo_data, seed_provider_data
from melonclaw.repository.mappers import _now
from melonclaw.services import runtime
from melonclaw.services.accounts import AccountService
from melonclaw.services.phone_auth import login_with_phone, send_phone_challenge

pytestmark = pytest.mark.skipif(not os.getenv("MELONCLAW_TEST_DATABASE_URL"), reason="需要专用测试库")
KEEP = ("tenants", "users", "user_phones", "registration_verifications")


async def name(engine):
    async with engine.connect() as c:
        schema = await c.scalar(text("SELECT current_schema()"))
        assert schema.startswith("test_melon_") and schema.isidentifier()
        return schema


async def compare(conn, source, dest):
    for table in KEEP:
        left, right = f"{source}.{table}", f"{dest}.{table}"
        columns = metadata.tables[table]
        for projection in (columns.primary_key.columns.keys(), columns.columns.keys()):
            fields = ",".join(projection)
            a, b = (f"SELECT {fields} FROM {side}" for side in (left, right))
            diff = await conn.scalar(text(f"SELECT count(*) FROM (({a} EXCEPT ALL {b}) UNION ALL ({b} EXCEPT ALL {a})) d"))
            assert diff == 0, (table, diff)
        assert await conn.scalar(text(f"SELECT (SELECT count(*) FROM {left})=(SELECT count(*) FROM {right})"))
        for key in columns.foreign_keys:
            assert await conn.scalar(text(f"SELECT count(*) FROM {right} t LEFT JOIN {dest}.{key.column.table.name} p "
                f"ON t.{key.parent.name}=p.{key.column.name} WHERE p.{key.column.name} IS NULL")) == 0


async def copy_accounts(db, source, *, interrupt=False):
    async with db.engine.begin() as conn:
        target = await conn.scalar(text("SELECT current_schema()"))
        if source == target or not source.startswith("test_melon_") or not source.isidentifier():
            raise DatabaseSchemaError("源和目标必须独立")
        expected = {*BUSINESS_TABLES, *CHECKPOINT_TABLES, *STORE_TABLES, "melonclaw_schema_updates"}
        inventory = await conn.execute(text("""
            SELECT relkind::text, relname FROM pg_class WHERE relnamespace=to_regnamespace(:ns)
            AND relkind IN ('r','p','f','S','m','v')
        """), {"ns": source})
        if set(inventory) != {("r", t) for t in expected} | {("v", "knowledge_search_chunks")}:
            raise DatabaseSchemaError("源对象清单不匹配")
        if await conn.scalar(text("""
            SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
            WHERE c.relnamespace=to_regnamespace(:ns) AND NOT t.tgisinternal
        """), {"ns": source}):
            raise DatabaseSchemaError("须先核对源触发器")
        tables = ",".join(f"{source}.{t}" for t in sorted(expected))
        await conn.exec_driver_sql(f"LOCK TABLE {tables} IN SHARE MODE NOWAIT")
        await db.initialize_empty(conn)
        for table in KEEP:
            fields = ",".join(metadata.tables[table].columns.keys())
            await conn.exec_driver_sql(f"INSERT INTO {table} ({fields}) SELECT {fields} FROM {source}.{table}")
            if interrupt and table == "users":
                raise RuntimeError("模拟导入中断")
        await compare(conn, source, target)
        assert await conn.scalar(text("SELECT count(*) FROM users WHERE user_id='admin' AND tenant_id='system'")) == 1
    await seed_provider_data(db)
    await setup_framework(db)


def backup_restore(url, source, restore):
    # 只处理本测试生成且内容已知的合成 dump，备份仅在内存中传递。
    u = make_url(url)
    env = dict(PATH=os.environ["PATH"], PGDATABASE=u.database, PGHOST=u.host or "",
               PGUSER=u.username or "", PGPASSWORD=u.password or "", PGPORT=str(u.port or 5432))
    backup = subprocess.run(["pg_dump", "--no-owner", "--no-acl", "--schema", source],
                            capture_output=True, env=env, check=True).stdout
    sql = backup.replace(b"CREATE SCHEMA "+source.encode()+b";", b"").replace(source.encode(), restore.encode())
    subprocess.run(["psql", "-X", "--single-transaction", "-v", "ON_ERROR_STOP=1"], input=sql,
                   env=env, capture_output=True, check=True)


async def smoke(url, schema, monkeypatch, root):
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("MELONCLAW_DATA_DIR", str(root / "data"))
    monkeypatch.setenv("MELONCLAW_WORKSPACE_DIR", str(root / "workspace"))
    for key, impl in (("Database", Database), ("open_memory_store", open_memory_store),
                      ("open_checkpoint_pool", open_checkpoint_pool)):
        monkeypatch.setattr(runtime, key, partial(impl, schema=schema))
    app = create_app()
    async with app.router.lifespan_context(app):
        await app.state.startup_task
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get("/api/ready")).status_code == 200
        assert await app.state.chat.runtime.models("admin") == {"items": [], "default_model_id": ""}


def test_offline_four_table_rehearsal(monkeypatch, tmp_path):
    async def run():
        url = os.environ["MELONCLAW_TEST_DATABASE_URL"]
        async with isolated_engine() as a, isolated_engine() as b, isolated_engine() as c:
            source, target, restore = await asyncio.gather(name(a), name(b), name(c))
            old = Database(url, schema=source)
            db = Database(url, schema=target)
            await old.open()
            await db.open()
            try:
                await old.create_schema()
                await seed_demo_data(old)
                await setup_framework(old)
                phone, secret, settings = "13800000000", uuid4().hex, sms_settings()
                async with a.begin() as conn:
                    await conn.execute(text("""INSERT INTO users(user_id,tenant_id,user_name_zh,password_hash,
                      tenant_status,deleted_phone_tail,created_at) VALUES
                      ('member','dep-a','测试',:h,'active',NULL,now()),('gone','dep-b','删除',NULL,'deleted','1234',now())"""), {"h": hash_password(secret)})
                    await conn.execute(text("""INSERT INTO user_phones(user_id,phone_hmac,phone_tail,verification_id,created_at)
                      VALUES('member',:digest,'0000','binding',now())"""), {"digest": phone_digest("+86"+phone, settings.phone_hmac_key)})
                    await conn.exec_driver_sql("INSERT INTO registration_verifications VALUES('gone','registration','sms_code','1234',now())")
                    await conn.exec_driver_sql("INSERT INTO sms_quotas VALUES('old',now(),1,now())")
                    await conn.exec_driver_sql("INSERT INTO store(prefix,key,value) VALUES('old','memory','{}')")
                await BusinessRepository(old).create_conversation("admin", None)
                for folder in ("data/skills/.operations", "data/skills/.snapshots", "workspace", "config", "audit"):
                    path = tmp_path / "old" / folder
                    path.mkdir(parents=True)
                    (path / "marker").write_text("old")
                shutil.copytree(tmp_path / "old", tmp_path / "backup")
                shutil.copytree(tmp_path / "backup", tmp_path / "restored")
                await asyncio.to_thread(backup_restore, url, source, restore)
                async with c.connect() as conn:
                    await compare(conn, source, restore)
                    assert await conn.scalar(text("SELECT count(*) FROM store")) == 1
                with pytest.raises(DatabaseSchemaError):
                    await copy_accounts(db, target)
                async with a.begin() as writer:
                    await writer.exec_driver_sql("LOCK TABLE users IN ROW EXCLUSIVE MODE")
                    with pytest.raises(DBAPIError) as blocked:
                        await copy_accounts(db, source)
                    assert blocked.value.orig.sqlstate == "55P03"
                with pytest.raises(RuntimeError, match="模拟导入中断"):
                    await copy_accounts(db, source, interrupt=True)
                await copy_accounts(db, source)
                with pytest.raises(DatabaseSchemaError):
                    await copy_accounts(db, source)
                assert await apply_schema_updates(db) == ()
                async with b.connect() as conn:
                    assert await conn.scalar(text("SELECT count(*) FROM melonclaw_schema_updates")) == len(UPDATES)
                    for table in (set(BUSINESS_TABLES)-set(KEEP)-{"model_providers"}) | {"store","checkpoints","checkpoint_blobs","checkpoint_writes"}:
                        assert await conn.scalar(text(f"SELECT count(*) FROM {table}")) == 0, table
                    assert await conn.scalar(text("SELECT count(*) FROM model_providers WHERE enabled OR api_key IS NOT NULL OR api_key_env<>''")) == 0
                repo = BusinessRepository(db)
                service = AccountService(repo)
                user = await service.session(await service.login("member", secret))
                assert user.tenant_id == "dep-a" and user.tenant_role == "member"
                assert await repo.active_user("gone") is None
                sms = FakeSms()
                challenge = await send_phone_challenge(repo, lambda: sms, settings, phone=phone, purpose="login",
                                                       source_ip="192.0.2.1", user_id=None, now=_now())
                assert await login_with_phone(repo, lambda: sms, settings, phone=phone,
                    challenge_id=challenge["challenge_id"], code="123456", clock=_now) == "member"
                await smoke(url, target, monkeypatch, tmp_path / "new")
                await smoke(url, restore, monkeypatch, tmp_path / "restored")
                assert (tmp_path / "restored/audit/marker").read_text() == "old"
                assert not (tmp_path / "new/workspace/marker").exists()
                async with a.connect() as conn:
                    await compare(conn, source, target)
                    assert await conn.scalar(text("SELECT count(*) FROM chat_conversations")) == 1
            finally:
                await db.close()
                await old.close()
    asyncio.run(run())


def test_initialization_rejects_duplicate_seed_without_echo(monkeypatch):
    from melonclaw import main_db_init

    async def run():
        async with isolated_engine() as engine:
            db = Database(os.environ["MELONCLAW_TEST_DATABASE_URL"], schema=await name(engine))
            monkeypatch.setenv("DATABASE_URL", db.database_url)
            monkeypatch.setattr(main_db_init, "Database", lambda _: db)

            async def duplicate(target):
                async with target.engine.begin() as conn:
                    await conn.exec_driver_sql("""INSERT INTO tenants(tenant_id,tenant_name_zh,created_at)
                        VALUES ('synthetic-private','first',now()),('synthetic-private','second',now())""")

            monkeypatch.setattr(main_db_init, "seed_demo_data", duplicate)
            with pytest.raises(DatabaseSchemaError, match="完整性") as failure:
                await main_db_init.initialize_database()
            assert "synthetic-private" not in str(failure.value)
            async with engine.connect() as conn:
                assert not await conn.scalar(text("SELECT count(*) FROM tenants"))
    asyncio.run(run())
