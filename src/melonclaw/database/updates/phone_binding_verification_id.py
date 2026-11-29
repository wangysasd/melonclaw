"""保留手机号绑定与删除账号的短信验证编号。"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


async def upgrade(connection: AsyncConnection) -> None:
    await connection.execute(
        text("ALTER TABLE user_phones ADD COLUMN IF NOT EXISTS verification_id VARCHAR(32)")
    )
    await connection.execute(
        text("ALTER TABLE users ADD COLUMN IF NOT EXISTS deleted_phone_verification_id VARCHAR(32)")
    )
    await connection.execute(
        text(
            """
            UPDATE user_phones up
            SET verification_id = rv.verification_id
            FROM registration_verifications rv
            WHERE up.user_id = rv.user_id AND up.verification_id IS NULL
            """
        )
    )
