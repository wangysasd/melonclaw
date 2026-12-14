"""升级只标记需核对的末轮，审批动作必须来自完整图状态。"""

from sqlalchemy import text


async def upgrade(conn):
    await conn.execute(text("""
        CREATE TABLE IF NOT EXISTS conversation_pending_interactions (
            conversation_id uuid PRIMARY KEY REFERENCES chat_conversations(id) ON DELETE CASCADE,
            assistant_message_id uuid NOT NULL REFERENCES chat_messages(id) ON DELETE CASCADE,
            request_id varchar(36) NOT NULL,
            phase varchar(16) NOT NULL CONSTRAINT ck_pending_phase
                CHECK (phase IN ('waiting', 'resuming', 'reconcile')),
            kind varchar(16) CONSTRAINT ck_pending_kind CHECK (kind IN ('approval', 'question')),
            payload jsonb
        )
    """))
    await conn.execute(text("""
        INSERT INTO conversation_pending_interactions
            (conversation_id, assistant_message_id, request_id, phase)
        SELECT conversation_id, id, request_id, 'reconcile' FROM (
            SELECT DISTINCT ON (conversation_id) conversation_id, id, request_id, status
            FROM chat_messages WHERE role='assistant' AND NOT (display_metadata ? 'task_run')
            ORDER BY conversation_id, seq DESC
        ) latest WHERE status IN ('interrupted', 'failed', 'pending')
        ON CONFLICT DO NOTHING
    """))
