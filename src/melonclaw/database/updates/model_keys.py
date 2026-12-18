"""停写窗口只迁移结构化模型引用。原文、幂等摘要及框架二进制历史不可改写。"""

from sqlalchemy import text

from melonclaw.database.errors import DatabaseSchemaError

PATHS = (
    ("tasks", "definition", "{model_id}"),
    ("task_runs", "config_snapshot", "{definition,model_id}"),
    ("task_operations", "response", "{definition,model_id}"),
    ("task_operations", "response", "{task,definition,model_id}"),
    ("task_operations", "response", "{config_snapshot,definition,model_id}"),
    ("task_operations", "response", "{run,config_snapshot,definition,model_id}"),
)
VALID = "^[a-z0-9][a-z0-9_-]{0,63}$"


async def upgrade(conn):
    if await conn.scalar(text("""
        SELECT EXISTS(SELECT FROM chat_messages WHERE status IN ('pending','interrupted'))
        OR EXISTS(SELECT FROM user_interactions WHERE status IN ('waiting','accepted','recovery_required'))
        OR EXISTS(SELECT FROM task_runs WHERE status IN ('queued','running'))
    """)):
        raise DatabaseSchemaError("请先在旧版排空聊天、交互审批和任务运行。")
    await conn.execute(text("""
        UPDATE chat_messages SET model_id=substr(model_id,8) WHERE model_id LIKE 'custom:%'
    """))
    await conn.execute(text("""
        UPDATE chat_messages m SET display_metadata=jsonb_set(display_metadata,'{events}',
            (SELECT jsonb_agg(CASE WHEN e->>'type'='model_usage' AND e->>'model_id' LIKE 'custom:%'
                THEN jsonb_set(e,'{model_id}',to_jsonb(substr(e->>'model_id',8))) ELSE e END ORDER BY n)
             FROM jsonb_array_elements(display_metadata->'events') WITH ORDINALITY AS a(e,n)))
        WHERE display_metadata @> '{"events":[{"type":"model_usage"}]}'
    """))
    if await conn.scalar(text("""
        SELECT EXISTS(SELECT FROM model_configs WHERE model_key !~ :valid)
            OR EXISTS(SELECT FROM chat_messages WHERE model_id !~ :valid)
            OR EXISTS(SELECT FROM chat_messages m CROSS JOIN LATERAL
                jsonb_array_elements(CASE WHEN jsonb_typeof(m.display_metadata->'events')='array'
                    THEN m.display_metadata->'events' ELSE '[]'::jsonb END) e
                WHERE e->>'type'='model_usage' AND nullif(e->>'model_id','') !~ :valid)
    """), {"valid": VALID}):
        raise DatabaseSchemaError("存在无法转换的模型键。")
    for table, field, path in PATHS:
        value = f"{field} #>> '{path}'"
        await conn.execute(text(f"""
            UPDATE {table} SET {field}=jsonb_set({field},'{path}',to_jsonb(substr({value},8)))
            WHERE ({value}) LIKE 'custom:%'
        """))
        if await conn.scalar(text(f"SELECT EXISTS(SELECT FROM {table} WHERE ({value}) !~ :valid)"),
                             {"valid": VALID}):
            raise DatabaseSchemaError("任务历史中存在无法转换的模型键。")
