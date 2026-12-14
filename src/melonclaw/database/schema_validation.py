"""业务 Schema 初始化和完整性检查。"""

from __future__ import annotations

from sqlalchemy import text

from melonclaw.database.constants import (
    BUSINESS_TABLES,
    CHECKPOINT_TABLES,
    STORE_TABLES,
)
from melonclaw.database.errors import DatabaseSchemaError
from melonclaw.database.knowledge_ddl import ensure_vector, verify_knowledge
from melonclaw.database.knowledge_schema import SEARCH_VIEW_SQL
from melonclaw.database.model_ddl import verify_chat_catalog
from melonclaw.database.schema import KNOWLEDGE_TABLES, metadata


class SchemaValidationMixin:
    async def create_schema(self) -> None:
        """由独立初始化命令调用；API lifespan 不会自动建表。"""

        async with self.engine.begin() as connection:
            await self.initialize_empty(connection)

    @classmethod
    async def initialize_empty(cls, connection):
        from melonclaw.database.update_runner import record_initialized_schema
        occupied = await connection.scalar(text("""
            SELECT EXISTS (SELECT FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname=current_schema() AND c.relkind IN ('r','p','v','m','f','S')
                AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid='pg_class'::regclass
                    AND d.objid=c.oid AND d.deptype='e'))
        """))
        if occupied:
            raise DatabaseSchemaError("目标非空，初始化已停止。已有库请使用 melonclaw-db-update。")
        await ensure_vector(connection)
        await connection.run_sync(metadata.create_all)
        await connection.execute(text(SEARCH_VIEW_SQL))
        await cls.verify_connection(connection)
        await record_initialized_schema(connection)

    async def verify_schema(
        self,
        *,
        require_checkpointer: bool = True,
        require_store: bool = False,
    ) -> None:
        async with self.engine.connect() as connection:
            await self.verify_connection(connection, require_checkpointer, require_store)

    @staticmethod
    async def verify_connection(connection, require_checkpointer=False, require_store=False):
        expected = list(BUSINESS_TABLES)
        if require_checkpointer:
            expected.extend(CHECKPOINT_TABLES)
        if require_store:
            expected.extend(STORE_TABLES)
        placeholders = ", ".join(f":table_{index}" for index in range(len(expected)))
        query = text(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = current_schema() AND table_type = 'BASE TABLE' AND table_name IN ("
            + placeholders
            + ")"
        )
        bind_values = {f"table_{index}": name for index, name in enumerate(expected)}
        result = await connection.execute(query, bind_values)
        found = {str(row[0]) for row in result.fetchall()}
        missing = [name for name in expected if name not in found]
        if missing:
            required = "、".join(missing)
            if {"tenants", "users"}.issubset(found):
                command = "uv run melonclaw-db-update"
                message = "数据库需要应用增量更新"
            else:
                command = "uv run melonclaw-db-init"
                message = "数据库尚未完成首次初始化"
            raise DatabaseSchemaError(
                f"{message}，缺少表：{required}。请运行 {command}。"
            )

        business_placeholders = ", ".join(
            f":business_{index}" for index in range(len(BUSINESS_TABLES))
        )
        column_query = text(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name IN ("
            + business_placeholders
            + ")"
        )
        business_values = {
            f"business_{index}": name
            for index, name in enumerate(BUSINESS_TABLES)
        }
        column_result = await connection.execute(column_query, business_values)
        actual_columns: dict[str, set[str]] = {
            table_name: set() for table_name in BUSINESS_TABLES
        }
        for table_name, column_name in column_result.fetchall():
            actual_columns[str(table_name)].add(str(column_name))

        mismatches: list[str] = []
        for table_name in BUSINESS_TABLES:
            expected_columns = set(metadata.tables[table_name].columns.keys())
            actual = actual_columns[table_name]
            missing_columns = sorted(expected_columns - actual)
            extra_columns = sorted(actual - expected_columns)
            if missing_columns:
                mismatches.append(
                    f"{table_name} 缺少列 {', '.join(missing_columns)}"
                )
            if extra_columns:
                mismatches.append(
                    f"{table_name} 存在未定义列 {', '.join(extra_columns)}"
                )
        if mismatches:
            details = "；".join(mismatches)
            raise DatabaseSchemaError(
                "数据库结构与当前 schema.py 不一致："
                f"{details}。请先运行 uv run melonclaw-db-update；"
                "若当前数据库不属于受支持的升级路径，再按重大变更流程重建。"
            )
        await verify_chat_catalog(connection)
        await verify_knowledge(connection, KNOWLEDGE_TABLES)
