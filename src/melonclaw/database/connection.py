"""业务数据库、Checkpointer 和 Memory Store 的连接管理。"""

from __future__ import annotations

import re
from typing import Any

from langgraph.store.postgres.aio import AsyncPostgresStore
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from melonclaw.core.database_url import DatabaseConfigurationError, derive_psycopg_database_url
from melonclaw.database.errors import (
    DatabaseUnavailableError,
)


def target_path(schema: str) -> str:
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema):
        raise DatabaseConfigurationError("数据库 schema 名称不合法。")
    return schema if schema == "public" else f"{schema},public"


async def open_checkpoint_pool(raw_url: str, *, schema: str | None = None) -> AsyncConnectionPool:
    """打开供 AsyncPostgresSaver 使用的 psycopg 异步连接池。"""

    connection_url = derive_psycopg_database_url(raw_url)
    pool = AsyncConnectionPool(
        connection_url,
        min_size=1,
        max_size=8,
        open=False,
        kwargs={
            **({"options": f"-c search_path={target_path(schema)}"} if schema else {}),
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
        },
        name="melonclaw-checkpointer",
    )
    try:
        await pool.open(wait=True)
    except Exception as exc:
        await pool.close()
        raise DatabaseUnavailableError(
            "PostgreSQL Checkpointer 连接失败，请检查 DATABASE_URL 和 PostgreSQL 认证配置。"
        ) from exc
    return pool


async def open_memory_store(
    raw_url: str, *, schema: str | None = None,
) -> tuple[Any, AsyncPostgresStore]:
    """打开长期 Memory 使用的异步 PostgreSQL Store。"""

    connection_url = derive_psycopg_database_url(raw_url)
    context_manager = AsyncPostgresStore.from_conn_string(
        connection_url,
        pool_config={"min_size": 1, "max_size": 8,
                     "kwargs": {"options": f"-c search_path={target_path(schema)}"} if schema else {}},
    )
    try:
        store = await context_manager.__aenter__()
    except Exception as exc:
        raise DatabaseUnavailableError(
            "PostgreSQL Memory Store 连接失败，请检查 DATABASE_URL 和 PostgreSQL 配置。"
        ) from exc
    return context_manager, store


async def close_memory_store(context_manager: Any) -> None:
    """关闭由 ``open_memory_store`` 创建的异步 Store 和连接池。"""

    if context_manager is not None:
        await context_manager.__aexit__(None, None, None)

