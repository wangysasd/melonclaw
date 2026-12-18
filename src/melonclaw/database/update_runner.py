"""执行已登记的数据库增量升级。"""

from __future__ import annotations

from sqlalchemy import text

from melonclaw.database.database import Database
from melonclaw.database.errors import DatabaseSchemaError
from melonclaw.database.updates import UPDATES


def _historical_names():
    from melonclaw.database.constants import BUSINESS_TABLES
    return (*BUSINESS_TABLES, "knowledge_search_chunks", "melonclaw_schema_updates")


async def apply_schema_updates(database: Database) -> tuple[str, ...]:
    """在同一事务中串行应用未执行的更新并记录成功项。"""

    applied_now: list[str] = []
    async with database.engine.begin() as connection:
        await connection.execute(
            text(
                "SELECT pg_advisory_xact_lock("
                "hashtext(current_schema()), hashtext('melonclaw-db-update'))"
            )
        )
        base_tables = await connection.execute(
            text(
                "SELECT to_regclass(format('%I.tenants', current_schema())), "
                "to_regclass(format('%I.users', current_schema()))"
            )
        )
        if any(value is None for value in base_tables.one()):
            raise DatabaseSchemaError(
                "未发现已有用户和租户表；首次初始化请运行 uv run melonclaw-db-init。"
            )

        await connection.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS melonclaw_schema_updates (
                    update_id VARCHAR(120) PRIMARY KEY,
                    description TEXT NOT NULL,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
        )
        result = await connection.execute(
            text("SELECT update_id FROM melonclaw_schema_updates")
        )
        applied = set(result.scalars().all())

        if isinstance(database, Database):
            known = sorted(step.update_id for step in UPDATES)
            if applied != set(known[:len(applied)]):
                raise DatabaseSchemaError("升级账本有缺口或未知版本，拒绝继续升级。")
            if await connection.scalar(text("""
                SELECT EXISTS(SELECT FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                    WHERE n.nspname='public' AND current_schema()<>'public'
                    AND c.relkind IN ('r','p','m','f','v','S') AND c.relname=ANY(:names))
            """), {"names": list(_historical_names())}):
                raise DatabaseSchemaError("public 存在同名业务对象，无法安全重放升级。")

        for update in sorted(UPDATES, key=lambda item: item.update_id):
            if update.update_id in applied:
                continue
            if update.update_id == "20261117_parser_model":
                await _parser_model_in_target(connection)
            else:
                await update.upgrade(connection)
            await connection.execute(
                text(
                    "INSERT INTO melonclaw_schema_updates (update_id, description) "
                    "VALUES (:update_id, :description)"
                ),
                {
                    "update_id": update.update_id,
                    "description": update.description,
                },
            )
            applied_now.append(update.update_id)

        if isinstance(database, Database):
            await database.verify_connection(connection)
    return tuple(applied_now)


async def record_initialized_schema(connection) -> None:
    """首次空库直接创建当前schema后登记基线，不重放旧升级。"""
    await connection.execute(text("""
        CREATE TABLE IF NOT EXISTS melonclaw_schema_updates (
            update_id VARCHAR(120) PRIMARY KEY,
            description TEXT NOT NULL,
            applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """))
    for step in UPDATES:
        await connection.execute(text("""
            INSERT INTO melonclaw_schema_updates(update_id,description) VALUES (:id,:description)
            ON CONFLICT(update_id) DO NOTHING
        """), {"id": step.update_id, "description": step.description})


async def _parser_model_in_target(conn):
    """D17 仅在重放未登记的步骤时使用目标命名空间，保留原脚本与账本。"""
    await conn.exec_driver_sql("""
        ALTER TABLE knowledge_bases ADD COLUMN IF NOT EXISTS parser_model_id uuid
        REFERENCES model_configs(id) ON DELETE RESTRICT
    """)
    await conn.exec_driver_sql("""
        CREATE INDEX IF NOT EXISTS ix_knowledge_bases_parser_model ON knowledge_bases(parser_model_id)
    """)
    valid = await conn.scalar(text("""
        SELECT EXISTS (
          SELECT FROM pg_attribute a
          JOIN pg_constraint f ON f.conrelid=a.attrelid AND f.conkey=ARRAY[a.attnum]
          JOIN pg_attribute m ON m.attrelid=f.confrelid AND f.confkey=ARRAY[m.attnum]
          JOIN pg_index i ON i.indrelid=a.attrelid AND i.indkey[0]=a.attnum
          WHERE a.attrelid=to_regclass(format('%I.knowledge_bases',current_schema()))
            AND a.attname='parser_model_id' AND NOT a.attnotnull AND a.atttypid='uuid'::regtype
            AND f.contype='f' AND f.confdeltype='r' AND f.convalidated
            AND m.attrelid=to_regclass(format('%I.model_configs',current_schema())) AND m.attname='id'
            AND i.indexrelid=to_regclass(format('%I.ix_knowledge_bases_parser_model',current_schema()))
            AND i.indisvalid AND i.indnatts=1 AND i.indpred IS NULL
        )
    """))
    if not valid:
        raise DatabaseSchemaError("历史解析模型列、外键或索引不匹配，升级已停止。")
