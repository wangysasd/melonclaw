"""历史提交的 PostgreSQL DDL 快照。不能使用当前 metadata 生成旧结构。"""
import asyncio
import json
import os
from pathlib import Path

import pytest
from isolated_postgres import isolated_engine
from sqlalchemy import text

from melonclaw.database import Database, DatabaseSchemaError
from melonclaw.database.update_runner import UPDATES, apply_schema_updates

pytestmark = pytest.mark.skipif(not os.getenv("MELONCLAW_TEST_DATABASE_URL"), reason="需要专用测试库")
LAST = {"e11c1be": "20261017_environment", "b1c9e6f": "20261117_knowledge",
        "d1379e0": "20261117_parser_model"}


def database_for(engine):
    db = Database(os.environ["MELONCLAW_TEST_DATABASE_URL"])
    db._engine = engine
    return db


async def history(conn, revision):
    # 从对应提交的 schema.py / knowledge_schema.py 编译，按表复用相同 DDL。
    snapshots = json.loads(Path(__file__).with_name("historical_schema.json").read_text())
    tables = {}
    for ref, delta in snapshots.items():
        tables.update(delta)
        if ref == revision:
            break
    statements = [stmt for group in tables.values() for stmt in group]
    for stmt in sorted(statements, key=lambda q: not q.startswith("CREATE TABLE")):
        await conn.exec_driver_sql(stmt)
    await conn.execute(text("""CREATE TABLE melonclaw_schema_updates(
        update_id varchar(120) primary key, description text not null,
        applied_at timestamptz not null default now())"""))
    await conn.execute(text("INSERT INTO melonclaw_schema_updates(update_id,description) VALUES (:id,:description)"),
                       [{"id": step.update_id, "description": step.description}
                        for step in UPDATES if step.update_id <= LAST[revision]])
    await conn.exec_driver_sql("INSERT INTO tenants(tenant_id,tenant_name_zh,created_at) VALUES ('system','系统',now())")
    await conn.exec_driver_sql("INSERT INTO users(user_id,tenant_id,user_name_zh,created_at) VALUES ('admin','system','管理员',now())")


@pytest.mark.parametrize("revision", LAST)
def test_history_to_current(revision):
    async def run():
        async with isolated_engine() as engine:
            db = database_for(engine)
            async with engine.begin() as conn:
                await history(conn, revision)
                assert bool(await conn.scalar(text("""SELECT count(*) FROM information_schema.columns
                    WHERE table_schema=current_schema() AND table_name='knowledge_bases'
                    AND column_name='parser_model_id'"""))) == (revision == "d1379e0")
            expected = tuple(sorted(step.update_id for step in UPDATES if step.update_id > LAST[revision]))
            assert await apply_schema_updates(db) == expected
            assert await apply_schema_updates(db) == ()
            await db.verify_schema(require_checkpointer=False)
            async with engine.connect() as conn:
                assert await conn.scalar(text("SELECT count(*) FROM users WHERE user_id='admin'")) == 1
                assert await conn.scalar(text("SELECT count(*) FROM melonclaw_schema_updates")) == len(UPDATES)
    asyncio.run(run())


def test_inconsistent_parser_column_aborts_upgrade():
    async def run():
        async with isolated_engine() as engine:
            db = database_for(engine)
            async with engine.begin() as conn:
                await history(conn, "b1c9e6f")
                await conn.exec_driver_sql("ALTER TABLE knowledge_bases ADD COLUMN parser_model_id text")
            with pytest.raises(DatabaseSchemaError):
                await apply_schema_updates(db)
            async with engine.connect() as conn:
                assert await conn.scalar(text("SELECT max(update_id) FROM melonclaw_schema_updates")) == LAST["b1c9e6f"]
    asyncio.run(run())


@pytest.mark.parametrize("invalid", [False, True], ids=["migrate", "wrong-space"])
def test_bound_history(monkeypatch, invalid):
    from melonclaw.core.config import load_settings
    from melonclaw.core.knowledge_embedding import embedding_config_id

    monkeypatch.setenv("KNOWLEDGE_EMBEDDING_URL", "https://example.invalid/v1/")
    monkeypatch.setenv("KNOWLEDGE_EMBEDDING_MODEL_NAME", "wrong" if invalid else "fixed")
    monkeypatch.setenv("KNOWLEDGE_EMBEDDING_DIMENSIONS", "1024")

    async def run():
        async with isolated_engine() as engine:
            db = database_for(engine)
            async with engine.begin() as conn:
                await history(conn, "d1379e0")
                await conn.exec_driver_sql("""INSERT INTO model_providers
                    (id,provider_key,scope,source_type,display_name,provider_type,base_url,created_by,created_at,updated_at)
                    VALUES (gen_random_uuid(),'knowledge-embedding-internal','global','system','fixed',
                    'openai_compatible','https://example.invalid/v1','admin',now(),now()),
                    (gen_random_uuid(),'normal','global','manual','normal','openai_compatible',
                    'https://example.invalid','admin',now(),now())""")
                await conn.exec_driver_sql("""INSERT INTO model_configs
                    (id,provider_key,model_key,model_name,scope,source_type,display_name,purpose,created_by,created_at,updated_at)
                    VALUES ('ee5aba4a-8f73-4c87-866f-19b5dc0d1024','knowledge-embedding-internal',
                    'knowledge-embedding-bge-m3','fixed','global','system','fixed','embedding','admin',now(),now()),
                    (gen_random_uuid(),'normal','parser','old','global','manual','old','document_parser','admin',now(),now())""")
                await conn.exec_driver_sql("""INSERT INTO knowledge_bases
                    (id,owner_user_id,name,embedding_model_id,parser_model_id,chunk_config,created_at,updated_at)
                    SELECT gen_random_uuid(),'admin','base','ee5aba4a-8f73-4c87-866f-19b5dc0d1024',id,'{}',now(),now()
                    FROM model_configs WHERE model_key='parser'""")
                await conn.exec_driver_sql("""INSERT INTO chat_conversations(id,user_id,created_at,updated_at)
                    VALUES (gen_random_uuid(),'admin',now(),now())""")
                await conn.exec_driver_sql("""INSERT INTO chat_messages
                    (id,conversation_id,seq,role,status,request_id,content,model_id,display_metadata,created_at,updated_at)
                    SELECT gen_random_uuid(),id,2,'assistant','completed','history','custom:old','custom:old',
                    '{"events":[{"type":"model_usage","model_id":"custom:old"},{"type":"text","text":"custom:old"}]}',
                    now(),now() FROM chat_conversations""")
                await conn.exec_driver_sql("""INSERT INTO tasks
                    (id,owner_user_id,tenant_id,conversation_id,name,definition,status,version,created_at,updated_at)
                    SELECT gen_random_uuid(),'admin','system',id,'demo',
                    '{"model_id":"custom:old","instruction":"custom:old"}','paused',1,now(),now()
                    FROM chat_conversations""")
                await conn.exec_driver_sql("""INSERT INTO task_runs
                    (id,task_id,owner_user_id,tenant_id,trigger_type,status,config_snapshot,
                     execution_context_id,queued_at,finished_at,created_at)
                    SELECT gen_random_uuid(),id,'admin','system','manual','succeeded',
                    jsonb_build_object('definition',definition),'demo',now(),now(),now() FROM tasks""")
                await conn.exec_driver_sql("""INSERT INTO task_operations
                    (owner_user_id,tenant_id,idempotency_key,request_digest,response,created_at)
                    SELECT 'admin','system','test',repeat('a',64),
                    jsonb_build_object('task',jsonb_build_object('definition',definition)),now() FROM tasks""")
            if invalid:
                with pytest.raises(DatabaseSchemaError, match="重建向量"):
                    await apply_schema_updates(db)
            else:
                await apply_schema_updates(db)
                assert not await apply_schema_updates(db)
            async with engine.connect() as conn:
                row = (await conn.execute(text("SELECT model_id,display_metadata,content FROM chat_messages"))).one()
                assert row.model_id == ("custom:old" if invalid else "old")
                events = row.display_metadata["events"] if invalid else await conn.scalar(
                    text("SELECT execution_snapshot->'observations' FROM chat_messages"))
                assert events[0]["model_id"] == row.model_id
                for sql in ("SELECT definition FROM tasks", "SELECT config_snapshot->'definition' FROM task_runs",
                            "SELECT response#>'{task,definition}' FROM task_operations"):
                    assert await conn.scalar(text(sql)) == {"model_id": row.model_id, "instruction": "custom:old"}
                assert await conn.scalar(text("SELECT request_digest FROM task_operations")) == "a" * 64
                assert row.content == events[1]["text"] == "custom:old"
                assert await conn.scalar(text("SELECT count(*) FROM model_configs")) == (2 if invalid else 0)
                if not invalid:
                    assert await conn.scalar(text("SELECT embedding_config_id FROM knowledge_bases")) == embedding_config_id(load_settings())
                    assert await conn.scalar(text("SELECT cardinality(base_ids) FROM retired_parser_models_20261213")) == 1
    asyncio.run(run())


@pytest.mark.parametrize("fault", ["none", "parent", "digest", "pending", "after_ddl"])
def test_execution_cutover(monkeypatch, fault):
    from types import SimpleNamespace
    from uuid import uuid4

    from melonclaw.core.task_history import source_digest
    from melonclaw.database import update_runner
    from melonclaw.database.updates import SchemaUpdate

    async def abort(conn):
        raise RuntimeError("rollback probe")

    async def run():
        assert UPDATES[-1].update_id == "20261213_05_execution_projection"
        async with isolated_engine() as engine:
            db = database_for(engine)
            async with engine.begin() as conn:
                await history(conn, "d1379e0")
            monkeypatch.setattr(update_runner, "UPDATES", UPDATES[:-1])
            await apply_schema_updates(SimpleNamespace(engine=engine))
            saved = json.loads(Path(__file__).with_name("fixtures").joinpath("phase4-execution.json").read_text())["history"]
            cid, aid = uuid4(), uuid4()
            if fault == "parent":
                saved["display_metadata"]["events"][0]["parent_call_id"] = "absent"
            row = dict(id=aid, role="assistant", seq=1, status="pending" if fault == "pending" else "completed",
                       content=saved["content"], display_metadata=saved["display_metadata"])
            source = dict(id=str(aid), seq=1, sha256="wrong" if fault == "digest" else source_digest(row))
            async with engine.begin() as conn:
                await conn.execute(text("""INSERT INTO chat_conversations(id,user_id,created_at,updated_at)
                    VALUES (:cid,'admin',now(),now())"""), {"cid": cid})
                await conn.execute(text("""INSERT INTO chat_messages
                    (conversation_id,id,role,seq,request_id,status,content,assistant_steps,display_metadata,ui_specs,created_at,updated_at)
                    VALUES (:cid,:id,'assistant',1,'r',:status,:content,:steps,:meta,:cards,now(),now()),
                           (:cid,gen_random_uuid(),'user',2,'next','completed','follow','[]',:context,'[]',now(),now())"""),
                                   dict(cid=cid, id=aid, status=row["status"], content=row["content"],
                                        steps=json.dumps(saved["assistant_steps"]), meta=json.dumps(row["display_metadata"]),
                                        cards=json.dumps(saved["ui_specs"]),
                                        context=json.dumps({"task_history": {"sources": [source]}})))
            monkeypatch.setattr(update_runner, "UPDATES", UPDATES + (
                (SchemaUpdate("zz", "probe", abort),) if fault == "after_ddl" else ()))
            if fault != "none":
                with pytest.raises(RuntimeError if fault == "after_ddl" else DatabaseSchemaError):
                    await apply_schema_updates(db)
                async with engine.connect() as conn:
                    assert await conn.scalar(text("SELECT assistant_steps FROM chat_messages WHERE seq=1")) == saved["assistant_steps"]
                    assert await conn.scalar(text("SELECT count(*) FROM melonclaw_schema_updates")) == len(UPDATES)-1
                return
            assert await apply_schema_updates(db) == (UPDATES[-1].update_id,)
            assert await apply_schema_updates(db) == ()
            async with engine.connect() as conn:
                msg = (await conn.execute(text("SELECT * FROM chat_messages WHERE seq=1"))).mappings().one()
                snap = msg["execution_snapshot"]
                assert snap["through"] == 0 and snap["steps"] == saved["assistant_steps"]
                assert snap["observations"] == saved["display_metadata"]["events"]
                assert msg["ui_specs"] == saved["ui_specs"] and msg["display_metadata"] == {}
                assert await conn.scalar(text("""SELECT display_metadata#>>'{task_history,sources,0,sha256}'
                    FROM chat_messages WHERE seq=2""")) == source_digest(msg)
    asyncio.run(run())
