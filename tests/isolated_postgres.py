"""每例新建 PostgreSQL schema。仅管理本上下文创建的随机对象。"""
import os
from contextlib import asynccontextmanager
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from melonclaw.core.database_url import normalize_async_database_url


@asynccontextmanager
async def isolated_engine():
    url = normalize_async_database_url(os.environ["MELONCLAW_TEST_DATABASE_URL"])
    if "test" not in (make_url(url).database or "").lower():
        raise RuntimeError("拒绝非测试库")
    schema = "test_melon_" + uuid4().hex
    control = create_async_engine(url)
    try:
        async with control.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        engine = create_async_engine(
            url, connect_args={"server_settings": {"search_path": f"{schema},public"}},
        )
        try:
            async with engine.connect() as conn:
                assert await conn.scalar(text("SELECT current_schema()")) == schema
            yield engine
        finally:
            await engine.dispose()
            async with control.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    finally:
        await control.dispose()
