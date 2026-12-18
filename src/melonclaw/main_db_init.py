"""独立初始化 MelonClaw 业务表和 LangGraph PostgreSQL Checkpointer。"""

from __future__ import annotations

import asyncio
import sys

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from melonclaw.core.config import load_settings
from melonclaw.database import (
    Database,
    DatabaseConfigurationError,
    DatabaseSchemaError,
    DatabaseUnavailableError,
    close_memory_store,
    open_checkpoint_pool,
    open_memory_store,
)
from melonclaw.repository import (
    BusinessRepository,
    seed_demo_data,
    seed_provider_data,
)
from melonclaw.services.result_index import extract_result_refs
from melonclaw.services.skill_index import reindex_skills_from_disk


async def initialize_database() -> None:
    settings = load_settings()
    database = Database(settings.database_url)
    try:
        await database.open()
        await database.create_schema()
        await seed_demo_data(database)
        await seed_provider_data(database)
        artifacts = await BusinessRepository(database).rebuild_artifacts(extract_result_refs)
        print(f"会话产物索引重建完成：{artifacts} 项交付。")
        # 索引重建必须排在种子用户之后：用户 Skill 行的 created_by 有外键约束。
        report = await reindex_skills_from_disk(
            BusinessRepository(database), settings.data_root
        )
        if report.changed:
            print(report.summary())
        await setup_framework(database)
    except IntegrityError:
        raise DatabaseSchemaError("初始化数据违反完整性约束，请检查系统账户与租户冲突。") from None
    finally:
        await database.close()


async def setup_framework(database):
    """框架包含并发索引，必须在业务事务提交后使用独立 autocommit 池。"""
    schema = database.schema
    context, store = await open_memory_store(database.database_url, schema=schema)
    try:
        await _verify_pool(store.conn, database)
        await store.setup()
    finally:
        await close_memory_store(context)
    pool = await open_checkpoint_pool(database.database_url, schema=schema)
    try:
        await _verify_pool(pool, database)
        await AsyncPostgresSaver(pool).setup()
    finally:
        await pool.close()
    await database.verify_schema(require_checkpointer=True, require_store=True)


async def _verify_pool(pool, database):
    async with database.engine.connect() as conn:
        expected = (await conn.execute(text("SELECT current_database(), current_schema()"))).one()
    async with pool.connection() as conn:
        row = await (await conn.execute("SELECT current_database() AS db, current_schema() AS ns")).fetchone()
        if (row["db"], row["ns"]) != tuple(expected) or not conn.autocommit:
            raise DatabaseSchemaError("框架连接池与业务库目标不一致。")


def main() -> None:
    try:
        asyncio.run(initialize_database())
    except (
        DatabaseConfigurationError,
        DatabaseSchemaError,
        DatabaseUnavailableError,
    ) as exc:
        print(f"数据库初始化失败：{exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    print(
        "MelonClaw 数据库初始化完成：业务表、PostgreSQL Checkpointer "
        "和 Memory Store 已就绪。"
    )


if __name__ == "__main__":
    main()
