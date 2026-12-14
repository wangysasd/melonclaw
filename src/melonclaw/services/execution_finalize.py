"""Agent 执行的收尾：失败/取消状态落库、用户问题账本封账、会话锁释放。

这几件事的共同点是"写最终状态、吞掉次要错误"，和流式编排本身无关；单独拎出来
也让 ``ExecutionService`` 不会被这些辅助分支撑到超过拆分上限。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any
from uuid import UUID

from melonclaw.core.agent_context import AgentContext
from melonclaw.core.genui_catalog import GenUIMessageBudget
from melonclaw.output.content import answer_text
from melonclaw.output.ui_specs import fallback_content_for_ui_only
from melonclaw.repository import BusinessRepository

if TYPE_CHECKING:  # pragma: no cover - 仅类型提示，避免与 execution 模块循环导入
    from melonclaw.services.execution import PreparedExecution

logger = logging.getLogger(__name__)


def replay_event(message: dict[str, Any], request_id: str) -> dict[str, Any]:
    """幂等请求直接回送已保存的快照，避免从合并文本反推流式顺序。"""
    from melonclaw.services.result_index import message_result_refs

    result = {
        "message_id": message["id"],
        "request_id": request_id,
        "execution_snapshot": message["execution_snapshot"],
        "ui_specs": message["ui_specs"],
        "execution_duration_ms": message.get("execution_duration_ms"),
        "replayed": True,
    }
    if message["status"] == "completed":
        return {**result, "type": "completed", "content": message["content"], "artifacts": message_result_refs(message)}
    return {**result, "type": "message_status", "status": message["status"], "error_code": message.get("error_code")}


async def mark_interaction_recovery_required(
    storage: BusinessRepository | None,
    conversation_id: UUID,
    interaction_id: UUID | None,
) -> None:
    """答案已收但这一轮没跑完时，把账本钉成"等待人工结束"。"""

    if interaction_id is None or storage is None:
        return
    try:
        await storage.mark_user_interaction_recovery_required(
            conversation_id,
            interaction_id,
        )
    except Exception:  # noqa: BLE001 - 不覆盖原始 Agent/取消错误
        logger.warning(
            "标记用户问题为待恢复失败：interaction_id=%s",
            interaction_id,
        )


async def mark_execution_status(
    storage: BusinessRepository | None,
    execution: "PreparedExecution",
    *,
    expected_status: str | tuple[str, ...],
    status: str,
    error_code: str,
    execution_snapshot: dict[str, Any] | None = None,
    ui_specs: list[dict[str, Any]] | None = None,
    content: str | None = None,
    execution_duration_ms: int | None = None,
    reconcile: bool = False,
) -> dict[str, Any] | None:
    """写入助手的最终状态；写不进去不抛错，保留原始异常给上层。"""

    if storage is None:
        return
    try:
        values: dict[str, Any] = {
            "status": status,
            "display_metadata": {},
            "error_code": error_code,
        }
        if reconcile:
            values["reconcile"] = True
        if execution_snapshot is not None:
            values["execution_snapshot"] = execution_snapshot
        if ui_specs is not None:
            values["ui_specs"] = ui_specs
        if content is not None:
            values["content"] = content
        if execution_duration_ms is not None:
            values["execution_duration_ms"] = execution_duration_ms
        return await storage.update_assistant(
            execution.conversation_id,
            execution.assistant_message_id,
            **values,
            expected_status=expected_status,
        )
    except Exception:  # noqa: BLE001 - 不覆盖原始 Agent/取消错误
        logger.warning("助手状态未保存，消息 %s", execution.assistant_message_id)


async def close_prepared(storage, execution):
    """响应头发送失败或第一帧前取消，生成器尚未接管清理。"""
    if execution.released or execution.lock_connection is None:
        return
    try:
        if execution.user_interaction_id:
            await mark_interaction_recovery_required(storage, execution.conversation_id, execution.user_interaction_id)
        if not execution.resuming or execution.user_interaction_id:
            await mark_execution_status(
                storage, execution, expected_status="interrupted" if execution.resuming else "pending",
                status="cancelled", error_code="cancelled", execution_snapshot=execution.execution_snapshot,
            )
    finally:
        await release_execution(storage, execution)


async def release_execution(
    storage: BusinessRepository | None,
    execution: "PreparedExecution",
) -> None:
    """释放本轮执行持有的会话锁；幂等，重复调用安全。"""

    if execution.released or execution.lock_connection is None:
        execution.released = True
        return
    execution.released = True
    if storage is not None:
        await storage.release_advisory_lock(
            execution.lock_connection,
            execution.conversation_id,
        )


async def build_execution_genui_budget(
    execution: "PreparedExecution",
    agent: Any | None = None,
) -> GenUIMessageBudget:
    """构造单消息 GenUI 预算并在恢复执行时从已落库 ui_specs 与 Checkpoint 重建已用额度。"""

    budget = GenUIMessageBudget(
        assistant_message_id=str(execution.assistant_message_id),
        user_message_id=str(execution.user_message_id or ""),
    )
    budget.hydrate_from_ui_specs(execution.ui_specs)
    if execution.resuming and agent is not None and execution.user_message_id:
        try:
            snapshot = await agent.aget_state(execution.config)
            values = getattr(snapshot, "values", None) or {}
            messages = values.get("messages") or ()
            budget.hydrate_attempts_from_messages(messages, str(execution.user_message_id))
        except Exception:  # noqa: BLE001 - 恢复尝试计数失败时保守沿用当前步
            logger.warning("重建 GenUI 尝试计数失败")
    return budget


def build_execution_agent_context(
    execution: "PreparedExecution",
    *,
    knowledge_note: str,
    selected_skills: tuple[str, ...] | None,
    genui_budget: GenUIMessageBudget,
) -> AgentContext:
    """构造单次执行注入的不可变 AgentContext。"""

    return AgentContext(
        user_id=execution.user_id,
        user_message_id=str(execution.user_message_id or ""),
        assistant_message_id=str(execution.assistant_message_id),
        conversation_id=str(execution.conversation_id),
        tenant_id=execution.tenant_id,
        tenant_name=execution.tenant_name,
        project_id=str(execution.project_id) if execution.project_id else "",
        project_name=execution.project_name or "",
        workdir_path=execution.workdir_path,
        request_id=execution.request_id,
        run_id=execution.run_id,
        worker_id=execution.worker_id,
        tenant_role=execution.tenant_role,
        tenant_status=execution.tenant_status,
        model_id=execution.model.profile_id,
        model_spec=execution.model.model_spec,
        memory_enabled=True,
        knowledge_base_ids=execution.knowledge_base_ids,
        knowledge_turn_note=knowledge_note,
        selected_skills=selected_skills,
        has_environment_draft=bool(execution.environment_operation_id),
        has_mcp_draft=execution.has_mcp_draft,
        genui_budget=genui_budget,
    )


def resolve_final_assistant_content(final_content: str, ui_specs: list[dict[str, Any]]) -> str:
    """无文本正文但已有已接纳 GenUI 卡片时，用脱敏标题收尾，允许仅卡片回复成功完成。"""

    if final_content:
        return final_content
    return fallback_content_for_ui_only(ui_specs)


async def latest_root_assistant_text(
    agent: Any,
    config: dict[str, Any],
) -> str:
    snapshot = await agent.aget_state(config)
    values = getattr(snapshot, "values", {}) or {}
    for message in reversed(values.get("messages", []) or []):
        message_type = getattr(message, "type", None)
        if isinstance(message, dict):
            message_type = message.get("role") or message.get("type")
            content = message.get("content", "")
            tool_calls = message.get("tool_calls")
        else:
            content = getattr(message, "content", "")
            tool_calls = getattr(message, "tool_calls", None)
        if message_type in {"ai", "assistant"}:
            return "" if tool_calls else answer_text(content).strip()
        if message_type in {"human", "user"}:
            break
    return ""


async def commit_interrupted_snapshot(
    storage: BusinessRepository,
    execution: "PreparedExecution",
    *,
    execution_snapshot: dict[str, Any],
    ui_specs: list[dict[str, Any]],
    execution_duration_ms: int,
    display_metadata: dict[str, Any],
    expected_status: str,
) -> None:
    """落库中断状态快照（提问或审批），保持与 completed 相同的 CAS 边界。"""

    await storage.update_assistant(
        execution.conversation_id,
        execution.assistant_message_id,
        status="interrupted",
        execution_snapshot=execution_snapshot,
        ui_specs=ui_specs,
        execution_duration_ms=execution_duration_ms,
        display_metadata=display_metadata,
        expected_status=expected_status,
    )


__all__ = [
    "build_execution_agent_context",
    "build_execution_genui_budget",
    "commit_interrupted_snapshot",
    "latest_root_assistant_text",
    "mark_execution_status",
    "mark_interaction_recovery_required",
    "release_execution",
    "resolve_final_assistant_content",
]
