"""用户问题答案的校验、幂等接收与 Agent 恢复。

取消（用户主动跳过，或问题过期后由服务端代答）同样走这条恢复通道：
只有真正用 ``Command(resume=...)`` 唤醒 Agent，Checkpoint 里挂起的
interrupt 才会解除，会话才能继续接收新消息。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID, uuid4

from melonclaw.core.user_input import USER_INPUT_KIND
from melonclaw.repository import (
    UserInteractionExpiredError,
)
from melonclaw.repository.user_interaction_lifecycle import (
    ANSWERED_STATUSES,
    UNANSWERED_STATUSES,
    UserInteractionStatus,
)
from melonclaw.services.execution import ExecutionService, PreparedExecution
from melonclaw.services.hitl import (
    aget_pending_interaction,
    build_user_input_resume_command,
)
from melonclaw.services.preparation import prepare_context, recovery_lock
from melonclaw.tool.user_input import USER_INPUT_ANSWER_CANCELLED

CANCEL_ANSWER: dict[str, Any] = {"type": USER_INPUT_ANSWER_CANCELLED}


def _is_expired(expires_at: str) -> bool:
    """判断问题账本是否已经过期；非法数据直接失败。"""

    parsed = datetime.fromisoformat(expires_at)
    if parsed.tzinfo is None:
        raise ValueError("用户问题的 expires_at 必须包含时区。")
    return parsed <= datetime.now(UTC)


class CancelReason(StrEnum):
    """发新消息前需要代答取消的原因。

    两种原因共用同一条恢复通道，差别只在「怎么定位账本」和「取消前要不要
    改写账本与助手状态」，这些差别全部写在 :data:`_CANCEL_POLICY` 里，
    不再用布尔参数在函数体里分叉。

    值直接引用账本状态常量：取消原因本来就是账本状态的一部分，字面量
    不该在这里再写一遍。
    """

    EXPIRED = UserInteractionStatus.EXPIRED
    RECOVERY_REQUIRED = UserInteractionStatus.RECOVERY_REQUIRED


@dataclass(frozen=True)
class _CancelPolicy:
    """一种取消原因对应的完整收尾方式。"""

    # 定位提问那一轮的助手消息：取未完成的那一条，还是取最新一条。
    assistant: Literal["incomplete", "latest"]
    # 是否要求账本已经过期。未过期的 waiting 卡片不能被新消息误取消。
    require_expired: bool
    # 取消前是否要把旧账本换成一本新的。recovery 那轮的原账本已经判定失败，
    # 必须换一本新账本才能重新进入接收流程。
    reopen_ledger: bool


_CANCEL_POLICY: dict[CancelReason, _CancelPolicy] = {
    CancelReason.EXPIRED: _CancelPolicy(
        assistant="incomplete",
        require_expired=True,
        reopen_ledger=False,
    ),
    CancelReason.RECOVERY_REQUIRED: _CancelPolicy(
        assistant="latest",
        require_expired=False,
        reopen_ledger=True,
    ),
}


def _cancel_reason(candidate: dict[str, Any] | None) -> CancelReason | None:
    """把一次账本查询的结果翻译成取消原因；不需要收尾时返回 None。"""

    if candidate is None:
        return None
    status = candidate["status"]
    if status == UserInteractionStatus.RECOVERY_REQUIRED:
        return CancelReason.RECOVERY_REQUIRED
    if status in UNANSWERED_STATUSES:
        return CancelReason.EXPIRED
    return None


class UserInputExecutionService:
    """把浏览器答案安全地转换成当前 checkpoint 的恢复命令。"""

    def __init__(self, execution: ExecutionService) -> None:
        self.execution = execution

    async def prepare(
        self,
        conversation_id: UUID,
        user_id: str,
        interaction_id: UUID,
        assistant_message_id: UUID,
        decision_request_id: str,
        answer: Any,
        *,
        allow_expired: bool = False,
        user_context=None,
        preparation=None,
    ) -> tuple[PreparedExecution, Any, dict[str, Any]] | dict[str, Any]:
        storage = self.execution.runtime.require_ready()
        await prepare_context(self.execution.conversations, conversation_id, user_id, user_context, storage=storage)
        async with recovery_lock(storage, conversation_id) as lease:
            return lease.handoff(await self._prepare_locked(
                lease.connection, conversation_id, user_id, interaction_id, assistant_message_id,
                decision_request_id, answer, allow_expired=allow_expired,
            ))

    async def _prepare_locked(self, lock_connection, conversation_id, user_id, interaction_id,
                              assistant_message_id, decision_request_id, answer, *, allow_expired):
        runtime = self.execution.runtime
        conversations = self.execution.conversations
        storage = runtime.require_ready()
        preparation = await prepare_context(conversations, conversation_id, user_id, storage=storage)
        context, conversation, project = preparation.user, preparation.conversation, preparation.project
        stored_interaction = await storage.get_user_interaction(
            conversation_id,
            context.user_id,
            interaction_id,
        )
        if stored_interaction is not None:
            if stored_interaction["assistant_message_id"] != str(assistant_message_id):
                raise ValueError("用户问题不存在或已刷新，请重新打开会话。")
            if stored_interaction["status"] in ANSWERED_STATUSES:
                stored_question = dict(stored_interaction["payload"])
                stored_question["id"] = stored_interaction["interrupt_id"]
                _, normalized_answer = build_user_input_resume_command(
                    stored_question,
                    answer,
                )
                accepted, is_new = await storage.accept_user_interaction(
                    conversation_id,
                    context.user_id,
                    interaction_id,
                    decision_request_id,
                    normalized_answer,
                )
                if not is_new:
                    return {
                        "interaction_id": accepted["id"],
                        "decision_request_id": accepted["decision_request_id"],
                        "assistant_message_id": accepted["assistant_message_id"],
                    }
            elif (
                stored_interaction["status"] == UserInteractionStatus.EXPIRED
                and not allow_expired
            ):
                raise UserInteractionExpiredError
        assistant = await storage.get_incomplete_assistant(
            conversation_id,
            context.user_id,
        )
        if assistant is None or assistant["id"] != str(assistant_message_id):
            raise ValueError("找不到等待用户回答的业务消息记录。")
        request_record = await storage.find_request(
            conversation_id,
            context.user_id,
            assistant["request_id"],
        )
        agent = await runtime.agent_for_conversation(
            conversation,
            project,
            (assistant.get("model") or {}).get("id"),
            runtime.capabilities_for_message(
                request_record.user_message if request_record is not None else None
            ), user_context=context, restoring=True,
        )
        latest_assistant = await storage.get_incomplete_assistant(
            conversation_id,
            context.user_id,
        )
        if (
            latest_assistant is None
            or latest_assistant["id"] != str(assistant_message_id)
        ):
            raise ValueError("找不到等待用户回答的业务消息记录。")
        pending = await aget_pending_interaction(
            agent.graph,
            runtime.conversation_config(conversation_id),
        )
        questions = [
            item for item in pending or [] if item.get("kind") == "user_question"
        ]
        if len(questions) != 1 or len(pending or []) != 1:
            raise ValueError("当前没有等待处理的用户问题卡片。")
        question = questions[0]
        if (stored_interaction is None or stored_interaction["status"] not in UNANSWERED_STATUSES
                or stored_interaction["interrupt_id"] != str(question["id"])
                or stored_interaction["payload"] != question):
            raise ValueError("用户问题不存在或已刷新，请重新打开会话。")
        return await self._accept_locked(
            lock_connection, preparation, conversation_id, assistant, request_record, agent,
            question, interaction_id, decision_request_id, answer, allow_expired,
        )

    async def _accept_locked(self, lock_connection, preparation, conversation_id, assistant,
                             request_record, agent, question, interaction_id, decision_request_id,
                             answer, allow_expired):
        runtime = self.execution.runtime
        storage = runtime.require_ready()
        context, conversation, project = preparation.user, preparation.conversation, preparation.project
        model = agent.resolved_model
        command, normalized_answer = build_user_input_resume_command(
            question,
            answer,
        )
        accepted, is_new = await storage.accept_user_interaction(
            conversation_id,
            context.user_id,
            interaction_id,
            decision_request_id,
            normalized_answer,
            allow_expired=allow_expired,
        )
        if not is_new:
            return {
                "interaction_id": accepted["id"],
                "decision_request_id": accepted["decision_request_id"],
                "assistant_message_id": accepted["assistant_message_id"],
            }
        return (
            PreparedExecution(
                conversation_id=conversation_id,
                project_id=UUID(project["id"]) if project is not None else None,
                project_name=project["name"] if project is not None else None,
                workdir_path=str(runtime.workspace_dir(conversation, project)),
                user_id=context.user_id,
                tenant_id=context.tenant_id,
                tenant_name=context.tenant_name_zh,
                tenant_role=context.tenant_role,
                tenant_status=context.tenant_status,
                request_id=assistant["request_id"],
                run_id=str(uuid4()),
                worker_id=runtime.worker_id,
                config=runtime.conversation_config(conversation_id),
                assistant_message_id=UUID(assistant["id"]),
                agent=agent,
                model=model,
                lock_connection=lock_connection,
                content=assistant["content"],
                user_interaction_id=interaction_id,
                resuming=True,
                user_message_id=UUID(request_record.user_message["id"]) if request_record else None,
                skill_id=ExecutionService._stored_skill_id(request_record.user_message) if request_record else None,
                knowledge_base_ids=tuple(request_record.user_message.get("display_metadata", {}).get("knowledge_base_ids", [])) if request_record else (),
                environment_operation_id=request_record.user_message.get("display_metadata", {}).get("environment_operation_id") if request_record else None,
                has_mcp_draft=bool(request_record.user_message.get("display_metadata", {}).get("has_mcp_draft")) if request_record else False,
                task_context={k: v for k, v in request_record.user_message.get("display_metadata", {}).items()
                              if k in {"task_history"}} if request_record else {},
                attachments=(
                    list(request_record.attachments)
                    if request_record is not None
                    else []
                ),
                execution_snapshot=dict(assistant["execution_snapshot"]),
                ui_specs=list(assistant.get("ui_specs") or []),
                execution_duration_ms=assistant["execution_duration_ms"],
            ),
            command,
            accepted,
        )

    async def cancel_before_new_message(
        self,
        conversation_id: UUID,
        user_id: str,
        *, preparation=None,
    ) -> bool:
        """发新消息前一次判断并收尾挂起的提问，正常 waiting 卡片保持不动。

        取消候选只查一次，查询结果直接交给锁内准备：判断要不要取消和真正
        取消必须基于同一份数据，否则中间几次数据库往返之后可能已经变了。
        """

        clean_user_id = user_id.strip()
        if not clean_user_id:
            return False
        storage = self.execution.runtime.require_ready()
        async with recovery_lock(storage, conversation_id) as lease:
            candidate = await storage.get_user_interaction_cancellation_candidate(conversation_id, clean_user_id)
            reason = _cancel_reason(candidate)
            if candidate is None or reason is None:
                return False
            prepared = await self._prepare_cancel(
                conversation_id, user_id, reason, candidate, lock_connection=lease.connection,
            )
            if prepared is None:
                return False
            lease.handoff(prepared)
            return await self._run_cancel(prepared)

    async def _prepare_cancel(
        self,
        conversation_id: UUID,
        user_id: str,
        reason: CancelReason,
        candidate: dict[str, Any],
        *, lock_connection,
    ) -> tuple[PreparedExecution, Any, dict[str, Any]] | dict[str, Any] | None:
        policy = _CANCEL_POLICY[reason]
        runtime = self.execution.runtime
        conversations = self.execution.conversations
        storage = runtime.require_ready()
        preparation = await prepare_context(conversations, conversation_id, user_id, storage=storage)
        context, conversation, project = preparation.user, preparation.conversation, preparation.project
        if policy.assistant == "latest":
            assistant = await storage.get_latest_assistant(
                conversation_id,
                context.user_id,
            )
        else:
            assistant = await storage.get_incomplete_assistant(
                conversation_id,
                context.user_id,
            )
        if (
            assistant is None
            or candidate is None
            or str(assistant["id"]) != str(candidate["assistant_message_id"])
        ):
            return None
        # 代答取消也必须沿用提问那一轮声明的能力，否则恢复用的 Agent 可能
        # 没有 ask_user，工具集和提问时不一致。
        request_record = await storage.find_request(
            conversation_id,
            context.user_id,
            assistant["request_id"],
        )
        agent = await runtime.agent_for_conversation(
            conversation,
            project,
            (assistant.get("model") or {}).get("id"),
            runtime.capabilities_for_message(
                request_record.user_message if request_record is not None else None
            ), user_context=context, restoring=True,
        )
        pending = await aget_pending_interaction(
            agent.graph,
            runtime.conversation_config(conversation_id),
        )
        questions = [
            item for item in pending or [] if item.get("kind") == USER_INPUT_KIND
        ]
        if len(questions) != 1 or len(pending or []) != 1:
            return None
        question = questions[0]
        settings = runtime.settings
        if settings is None:
            raise RuntimeError("运行配置尚未加载。")
        if policy.require_expired and not _is_expired(candidate["expires_at"]):
            return None
        if not policy.reopen_ledger and (
            candidate["interrupt_id"] != str(question["id"])
            or candidate["payload"] != question
        ):
            # recovery 那轮的账本是下面新建的，没有可比对的旧快照；其余情况必须
            # 确认账本和 checkpoint 还是同一个问题，否则唤醒的可能不是当初提问
            # 的那一轮。
            return None
        interaction = candidate
        if policy.reopen_ledger:
            async with storage.interaction_transaction():
                interaction = await storage.create_or_get_user_interaction(
                    conversation_id,
                    UUID(assistant["id"]),
                    context.user_id,
                    str(question["id"]),
                    question,
                    settings.user_input_ttl_seconds,
                )
                await storage.discard_recovery_required_interaction(
                    conversation_id,
                    UUID(candidate["id"]),
                )
                # 仅用于服务端取消。接受前重启仍按原失败轮处理。
                reopened = await storage.update_assistant(
                    conversation_id,
                    UUID(assistant["id"]),
                    status="interrupted",
                    display_metadata=dict(assistant["display_metadata"]),
                    error_code=None,
                    expected_status=("failed", "cancelled"),
                )
                await storage.mark_cancellation_pending(conversation_id, UUID(assistant["id"]), assistant["request_id"])
                # 使用上面的锁内完整图状态，只有短事务提交成功才能移交执行。
                return await self._accept_locked(
                    lock_connection, preparation, conversation_id, reopened, request_record, agent,
                    question, UUID(interaction["id"]), str(uuid4()), dict(CANCEL_ANSWER), True,
                )
        return await self._prepare_locked(
            lock_connection, conversation_id,
            context.user_id,
            UUID(interaction["id"]),
            UUID(assistant["id"]),
            str(uuid4()),
            dict(CANCEL_ANSWER),
            allow_expired=True,
        )

    async def _run_cancel(
        self,
        prepared: tuple[PreparedExecution, Any, dict[str, Any]] | dict[str, Any],
    ) -> bool:
        """消费一次取消恢复的完整事件流，确保会话锁最终被释放。"""

        if isinstance(prepared, dict):
            # 同样的取消已经接收过，直接重放，不必再次唤醒 Agent。
            return True
        execution, command, _ = prepared
        async for _ in self.execution.stream_execution(
            execution,
            agent_input=command,
        ):
            pass
        return True


__all__ = ["CancelReason", "UserInputExecutionService"]
