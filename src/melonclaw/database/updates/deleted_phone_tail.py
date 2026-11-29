"""保留删除账号前已验证绑定的脱敏尾号和绑定时间。"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


async def upgrade(connection: AsyncConnection) -> None:
    await connection.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS deleted_phone_tail VARCHAR(4)"))
    await connection.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS deleted_phone_bound_at TIMESTAMPTZ"))
