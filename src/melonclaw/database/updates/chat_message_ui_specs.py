"""为 chat_messages 增加独立的 ui_specs JSONB 列。"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


async def upgrade(connection: AsyncConnection) -> None:
    await connection.execute(
        text(
            "ALTER TABLE chat_messages "
            "ADD COLUMN IF NOT EXISTS ui_specs JSONB NOT NULL DEFAULT '[]'::jsonb"
        )
    )
