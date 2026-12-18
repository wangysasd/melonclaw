"""暂停与投影共享业务提交。图只在流结束、显式恢复和启动对账时访问。"""
import logging
from types import SimpleNamespace

from melonclaw.core.user_input import USER_INPUT_RECOVERY_REQUIRED
from melonclaw.repository.pending import interaction_write
from melonclaw.services.errors import AgentExecutionError
from melonclaw.services.execution_finalize import commit_interrupted_snapshot
from melonclaw.services.hitl import (
    approval_batch_id_for,
    pending_from_snapshot,
    serialize_pending_approval,
    serialize_pending_user_question,
)
from melonclaw.services.preparation import prepare_context, recovery_lock

logger = logging.getLogger(__name__)


async def commit_completed(storage, execution, **snapshot):
    args = execution.conversation_id, execution.assistant_message_id
    if not execution.user_interaction_id:
        return await storage.update_assistant(*args, **snapshot)
    async with interaction_write(storage):
        await storage.resolve_user_interaction(execution.conversation_id, execution.user_interaction_id)
        return await storage.update_assistant(*args, **snapshot)


async def commit_pause(storage, execution, settings, *, pending, display_metadata, **snapshot):
    cid, aid = execution.conversation_id, execution.assistant_message_id
    metadata = dict(display_metadata)
    metadata.pop("pending_interaction", None)
    metadata.pop("pending_approval", None)
    async with interaction_write(storage):
        if execution.user_interaction_id:
            await storage.resolve_user_interaction(cid, execution.user_interaction_id)
        if any(item["kind"] == "user_question" for item in pending):
            if len(pending) != 1 or not settings:
                raise AgentExecutionError("一次执行只能等待一张用户问题卡片。")
            question = pending[0]
            record = await storage.create_or_get_user_interaction(
                cid, aid, execution.user_id, str(question["id"]), question, settings.user_input_ttl_seconds,
            )
            payload = serialize_pending_user_question(
                question, interaction_id=record["id"], assistant_message_id=str(aid),
                expires_at=record["expires_at"],
            )
            metadata["pending_interaction"] = payload
            kind, event = "question", "user_input_required"
        else:
            batch = approval_batch_id_for(pending, assistant_message_id=str(aid))
            metadata["pending_approval"] = dict(approval_batch_id=batch, assistant_message_id=str(aid))
            payload = serialize_pending_approval(pending, **metadata["pending_approval"])
            kind, event = "approval", "approval_required"
        await commit_interrupted_snapshot(storage, execution, display_metadata=metadata, **snapshot)
        await storage.put_projection(cid, aid, execution.request_id, kind, payload)
    return {"type": event, "request": payload}


async def retry_pause(storage, execution, settings, pause):
    # 原锁未释放，图已确认挂起。失败重试只落业务表，不重新调用工具。
    try:
        await commit_pause(storage, execution, settings, expected_status="failed", **pause)
    except Exception:
        logger.warning("挂起记录写入失败，留待重启核对。")


async def reconcile_pending(runtime, conversations):
    storage = runtime.require_ready()
    for row in await storage.reconciliation_candidates():
        cid, uid = row["conversation_id"], row["user_id"]
        try:
            async with recovery_lock(storage, cid):
                ctx = await prepare_context(conversations, cid, uid, storage=storage)
                await _restore(runtime, storage, ctx, row)
        except Exception:
            logger.warning("待交互记录暂时无法核对，会话 %s", cid)


async def _restore(runtime, storage, ctx, row):
    cid, aid, uid = row["conversation_id"], row["assistant_message_id"], row["user_id"]
    assistant = await storage.get_latest_assistant(cid, uid)
    if (not assistant or str(assistant["id"]) != str(aid)
            or assistant["request_id"] != row["request_id"]
            or assistant["status"] not in ("interrupted", "failed")):
        await storage.forget_projection(aid)
        return
    accepted = await storage.unfinished_answer(cid, aid)
    if accepted:
        async with interaction_write(storage):
            await storage.mark_user_interaction_recovery_required(cid, accepted)
            await storage.update_assistant(cid, aid, status="failed", error_code=USER_INPUT_RECOVERY_REQUIRED,
                                           expected_status=assistant["status"])
        return
    message = await storage.get_request_user_message(cid, uid, row["request_id"])
    model = await runtime.model_for_message(uid, assistant)
    agent = await runtime.agent_for_conversation(
        ctx.conversation, ctx.project, model, runtime.capabilities_for_message(message),
        user_context=ctx.user, restoring=True,
    )
    state = await agent.graph.aget_state(runtime.conversation_config(cid))
    pending = pending_from_snapshot(state)
    human_id = next((item.id for item in reversed(state.values.get("messages", []))
                     if getattr(item, "type", "") == "human"), None)
    if not pending or not message or str(human_id) != str(message["id"]):
        if assistant["status"] == "interrupted":
            await storage.update_assistant(cid, aid, status="failed", error_code="stale_pending",
                                           expected_status="interrupted")
        else:
            await storage.forget_projection(aid)
        return
    execution = SimpleNamespace(conversation_id=cid, assistant_message_id=aid, request_id=row["request_id"],
                                user_id=uid, user_interaction_id=None)
    await commit_pause(
        storage, execution, runtime.settings, pending=pending,
        display_metadata=assistant["display_metadata"], execution_snapshot=assistant["execution_snapshot"],
        ui_specs=assistant.get("ui_specs"), execution_duration_ms=assistant["execution_duration_ms"],
        expected_status=assistant["status"],
    )
