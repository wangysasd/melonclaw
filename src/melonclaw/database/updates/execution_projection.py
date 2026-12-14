"""在停写事务中转换完整消息，不从已合并的文本推测原始帧。"""
import json
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import text

from melonclaw.core.task_history import source_digest
from melonclaw.database.errors import DatabaseSchemaError


def require(condition):
    if not condition:
        raise DatabaseSchemaError("执行历史结构、父调用或任务来源无法无损转换。")


def validate(steps, events, status):
    require(isinstance(steps, list) and isinstance(events, list))
    ids, orders, calls, parents = set(), set(), set(), {}
    for step in steps:
        require(isinstance(step, dict) and step.get("id") and isinstance(step.get("ordinal"), int))
        require(step["id"] not in ids and step["ordinal"] not in orders)
        ids.add(step["id"])
        orders.add(step["ordinal"])
        for call in step.get("tool_calls", []):
            key = (None, call.get("call_id"))
            require(key[1] and key not in calls)
            calls.add(key)
    for event in events:
        require(isinstance(event, dict) and isinstance(event.get("type"), str))
        if not event["type"].startswith("subagent_"):
            require(event["type"] in {"text", "model_usage", "context_usage"})
            continue
        child = event.get("subagent_id")
        require(child)
        if event.get("parent_call_id"):
            link = (event.get("parent_subagent_id"), event["parent_call_id"])
            require(parents.setdefault(child, link) == link)
        if event["type"] in {"subagent_tool_call", "subagent_tool_result"}:
            require(event.get("call_id") or event.get("call_key"))
            calls.add((child, event.get("call_id") or event["call_key"]))
    for child, link in parents.items():
        # 失败和取消可保留尚未收到父调用的部分轨迹。
        require(link in calls or status in {"failed", "cancelled"})
        seen = set()
        while child in parents:
            require(child not in seen)
            seen.add(child)
            child = parents[child][0]


def convert(row, digests):
    meta = dict(row["display_metadata"])
    previous = source_digest(row)
    history = meta.get("task_history")
    if history is not None:
        for source in history["sources"]:
            old = digests.get(source["id"])
            require(old and (source["seq"], source["sha256"]) == old[:2])
            source["sha256"] = old[2]
    snapshot = {}
    steps = row["assistant_steps"]
    if row["role"] == "assistant" and "task_run" not in meta:
        observations = meta.pop("events", [])
        validate(steps, observations, row["status"])
        snapshot = {
            "run_id": str(uuid5(NAMESPACE_URL, f"melonclaw/{row['conversation_id']}/{row['id']}/baseline")),
            "through": 0, "steps": steps, "observations": observations,
            "timings": meta.pop("timings", {"preparation_ms": 0, "activities": []}),
        }
    else:
        require(steps == [] and "events" not in meta and "timings" not in meta)
    digests[str(row["id"])] = (row["seq"], previous, source_digest({**row, "display_metadata": meta}))
    return snapshot, meta


async def upgrade(conn):
    if await conn.scalar(text("""
        SELECT EXISTS(SELECT FROM chat_messages WHERE status IN ('pending','interrupted'))
        OR EXISTS(SELECT FROM user_interactions WHERE status IN ('waiting','accepted','recovery_required'))
        OR EXISTS(SELECT FROM task_runs WHERE status IN ('queued','running'))
        OR EXISTS(SELECT FROM conversation_pending_interactions WHERE phase IN ('waiting','resuming'))
    """)):
        raise DatabaseSchemaError("请先在原版本排空聊天、审批、问题和后台运行。")
    await conn.exec_driver_sql("ALTER TABLE chat_messages ADD COLUMN execution_snapshot jsonb NOT NULL DEFAULT '{}'")
    digests = {}
    current = None
    cursor = {}
    while True:
        where = "WHERE (conversation_id,seq) > (:cid,:seq)" if cursor else ""
        rows = (await conn.execute(text(f"""
            SELECT id,conversation_id,seq,role,status,content,assistant_steps,display_metadata
            FROM chat_messages {where} ORDER BY conversation_id,seq LIMIT 64
        """), cursor)).mappings().all()
        if not rows:
            break
        for row in rows:
            cursor = {"cid": row["conversation_id"], "seq": row["seq"]}
            if row["conversation_id"] != current:
                current = row["conversation_id"]
                digests.clear()
            snapshot, meta = convert(row, digests)
            saved = (await conn.execute(text("""
                UPDATE chat_messages SET execution_snapshot=:snapshot,display_metadata=:meta
                WHERE id=:id RETURNING execution_snapshot, display_metadata
            """), dict(id=row["id"], snapshot=json.dumps(snapshot), meta=json.dumps(meta)))).one()
            require(saved[0] == snapshot and saved[1] == meta)
    await conn.exec_driver_sql("ALTER TABLE chat_messages DROP COLUMN assistant_steps")
