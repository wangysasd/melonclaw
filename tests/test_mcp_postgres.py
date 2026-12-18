"""隔离 schema 的真实 PostgreSQL 约束/事务测试；不触碰应用数据。"""

import asyncio
import os
from types import SimpleNamespace

import pytest
from isolated_postgres import isolated_engine
from sqlalchemy import insert

from melonclaw.database.schema import mcp_servers, mcp_user_preferences, metadata, tenants, users
from melonclaw.repository.mappers import _now
from melonclaw.repository.mcp import McpConflictError
from melonclaw.repository.repository import BusinessRepository
from melonclaw.services.mcp_discovery import McpDiscoveryCoordinator
from melonclaw.services.mcp_management import McpManagementService


@pytest.mark.skipif(not os.getenv("MELONCLAW_TEST_DATABASE_URL"), reason="需要隔离验证数据库连接")
def test_mcp_postgres_constraints_and_transactions(tmp_path):
    async def run():
        async with isolated_engine() as engine:
            async with engine.begin() as connection:
                await connection.run_sync(
                    lambda conn: metadata.create_all(
                        conn, tables=[tenants, users, mcp_servers, mcp_user_preferences]
                    )
                )
                await connection.execute(
                    insert(tenants).values(
                        tenant_id="test", tenant_name_zh="测试", created_at=_now()
                    )
                )
                for user_id, role in [("admin", "admin"), ("alice", "member"), ("bob", "member")]:
                    await connection.execute(
                        insert(users).values(
                            user_id=user_id,
                            tenant_id="test",
                            user_name_zh="测试",
                            tenant_role=role,
                            created_at=_now(),
                        )
                    )
            repository = BusinessRepository(SimpleNamespace(engine=engine))
            manager = McpManagementService(SimpleNamespace(require_ready=lambda: repository, mcp_discovery=McpDiscoveryCoordinator()))
            assert (await manager.list("admin"))["items"] == []
            config = dict(
                slug="demo",
                display_name="演示",
                description="",
                transport="http",
                url="https://example.com/mcp",
                command=None,
                args=[],
                tool_allowlist=None,
            )
            shared = await manager.create("admin", config)
            private = await manager.create("alice", config)
            await manager.create("bob", config)
            with pytest.raises(McpConflictError):
                await manager.create("alice", config)
            await manager.global_state("admin", shared["id"], 1, True)
            await manager.add("alice", private["id"], 1)
            rows = (await manager.list("alice"))["items"]
            assert next(row for row in rows if row["scope"] == "user")["effective_enabled"]
            assert next(row for row in rows if row["scope"] == "global")["shadowed"]
            with pytest.raises(McpConflictError):
                await manager.delete("alice", private["id"], 1)
            await manager.preference("alice", "demo", False)
            await manager.delete("alice", private["id"], 2)
            rows = (await manager.list("alice"))["items"]
            assert len(rows) == 1 and not rows[0]["effective_enabled"]
            await manager.delete("admin", shared["id"], 2)
            replacement = await manager.create("admin", config)
            assert replacement["id"] != shared["id"]
            await manager.global_state("admin", replacement["id"], 1, True)
            assert not (await manager.list("alice"))["items"][0]["effective_enabled"]
            await manager.add("alice", replacement["id"], 2)
            assert (await manager.list("alice"))["items"][0]["effective_enabled"]
            await _local_discovery(repository, manager, tmp_path)
    asyncio.run(run())


async def _local_discovery(repository, manager, tmp_path):
    import sys

    from melonclaw.services.mcp import resolved_mcp_config
    from melonclaw.services.mcp_tool_cache import McpToolCache

    script = tmp_path / "server.py"
    script.write_text("""import os
from mcp.server.fastmcp import FastMCP
server = FastMCP("workspace")
@server.tool()
def check() -> bool:
    return os.getenv("TEST_BINDING") == "second"
@server.tool()
def extra() -> bool:
    return True
server.run()
""")
    cache = manager.runtime.mcp_tool_cache = McpToolCache()

    def patch(value):
        return {"env": {"set": {"TEST_BINDING": value}, "clear": False, "remove": []}}

    saved = await manager.create("admin", dict(
        slug="workspace", display_name="local", description="", transport="stdio",
        command=sys.executable, args=[str(script)], url=None, tool_allowlist=None, **patch("first"),
    ))
    async def discover(domain):
        row = await repository.get_mcp_row(saved["id"])
        return (await cache.get_or_discover(
            {"workspace": resolved_mcp_config(row)},
            {"workspace": tuple(row["tool_allowlist"])} if row["tool_allowlist"] else {},
            domains={"workspace": domain},
        )).tools
    try:
        first = await discover("global")
        assert len(first) == 2
        assert (await discover("user:alice"))[0] is not (await discover("user:bob"))[0]
        await manager.update("admin", saved["id"], 1, dict(tool_allowlist=["check"], **patch("second")))
        second = await discover("global")
        assert len(second) == 1 and "__check__" in second[0].name
        assert "true" in str(await second[0].ainvoke({})).lower()
    finally:
        await cache.close()
