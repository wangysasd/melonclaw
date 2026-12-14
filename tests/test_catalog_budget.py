"""真实 SELECT 数量包含管理入口的一次身份解析，不记录 SQL 参数。"""
import asyncio
import os
from types import SimpleNamespace

import pytest
from isolated_postgres import isolated_engine
from sqlalchemy import event
from test_runtime_models import make_runtime

from melonclaw.database.schema import metadata
from melonclaw.repository import BusinessRepository, seed_demo_data
from melonclaw.services.resource_service import ResourceService


@pytest.mark.skipif(not os.getenv("MELONCLAW_TEST_DATABASE_URL"), reason="需要专用测试库")
@pytest.mark.parametrize("size", [1, 50])
def test_catalog_query_budget(size):
    async def run():
        async with isolated_engine() as engine:
            db = SimpleNamespace(engine=engine)
            async with engine.begin() as conn:
                await conn.run_sync(metadata.create_all)
            await seed_demo_data(db)
            repo = BusinessRepository(db)
            runtime = make_runtime(repo)
            service = ResourceService(runtime)
            for i in range(size):
                await repo.create_provider_row(provider_key=f"p{i}", scope="global", source_type="manual",
                    display_name="provider", provider_type="openai_compatible", base_url="https://example.invalid",
                    api_key="synthetic-shared", models_endpoint=None, created_by="admin")
                await repo.create_model_row(model_key=f"m{i}", provider_key=f"p{i}", scope="global",
                    source_type="manual", display_name="model", model_name="demo", created_by="admin")
            statements = []

            @event.listens_for(engine.sync_engine, "before_cursor_execute")
            def count(conn, cursor, statement, *args):
                statements.append(statement.split()[0])

            counts = []
            for read in (runtime.models, runtime._resolve_default_model, service.list_models, service.list_providers):
                statements.clear()
                result = await read("admin")
                counts.append(len(statements))
                assert "synthetic-shared" not in repr(result)
                if isinstance(result, dict):
                    assert len(result["items"]) == size
            assert counts == [1, 1, 2, 2]
    asyncio.run(run())
