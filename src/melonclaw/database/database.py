"""数据库基础设施门面，管理 Engine 和 Schema 生命周期。"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from melonclaw.core.database_url import normalize_async_database_url
from melonclaw.database.connection import target_path
from melonclaw.database.errors import DatabaseUnavailableError
from melonclaw.database.schema_validation import SchemaValidationMixin


class Database(SchemaValidationMixin):
    """使用 SQLAlchemy AsyncEngine 提供数据库基础能力。"""

    def __init__(self, database_url: str, *, schema: str | None = None) -> None:
        self.schema = schema
        self.database_url = database_url
        self._engine: AsyncEngine | None = None

    @property
    def engine(self) -> AsyncEngine:
        if self._engine is None:
            raise RuntimeError("业务数据库尚未打开。")
        return self._engine

    async def open(self) -> None:
        if self._engine is not None:
            return
        async_url = normalize_async_database_url(self.database_url)
        engine = create_async_engine(
            async_url,
            connect_args={"server_settings": {"search_path": target_path(self.schema)}} if self.schema else {},
            hide_parameters=True,
            pool_pre_ping=True,
            pool_size=5,
            max_overflow=10,
        )
        try:
            async with engine.connect() as connection:
                actual = await connection.scalar(text("SELECT current_schema()"))
                if not actual or self.schema and actual != self.schema:
                    raise DatabaseUnavailableError("数据库目标 schema 不存在或无权限。")
        except Exception as exc:
            await engine.dispose()
            raise DatabaseUnavailableError(
                "业务数据库连接失败，请检查 DATABASE_URL 和 PostgreSQL 认证配置。"
            ) from exc
        self._engine = engine

    async def close(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None
