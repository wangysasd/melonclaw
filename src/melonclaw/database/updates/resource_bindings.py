"""无真实消息绑定的旧草稿不得继续审批。"""
from sqlalchemy import text

from melonclaw.database.errors import DatabaseSchemaError


async def upgrade(conn):
    if await conn.scalar(text("""
        SELECT EXISTS(SELECT FROM environment_operations WHERE status IN ('prepared','staged')
            AND expires_at > now()) OR EXISTS(SELECT FROM mcp_install_drafts WHERE expires_at > now())
    """)):
        raise DatabaseSchemaError("请先排空审批，等待旧版 24 小时草稿窗口结束。")
    await conn.execute(text("DELETE FROM mcp_install_drafts WHERE expires_at <= now()"))
    await conn.execute(text("UPDATE environment_operations SET status='expired', payload=NULL "
                            "WHERE status IN ('prepared','staged')"))
    await conn.execute(text("ALTER TABLE environment_operations ADD COLUMN IF NOT EXISTS binding jsonb"))
    await conn.execute(text("ALTER TABLE mcp_install_drafts ADD COLUMN binding jsonb NOT NULL"))
