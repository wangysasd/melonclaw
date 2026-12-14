"""Agent 消息执行、HITL 恢复和执行事件流。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing
from time import perf_counter
from typing import Any
from uuid import UUID, uuid4

from langgraph.errors import GraphDrained
from sqlalchemy.ext.asyncio import AsyncConnection

from melonclaw.agent.profile import BuiltAgent
from melonclaw.core.agent_errors import execution_error_code, execution_error_message
from melonclaw.core.model_catalog import ResolvedModel
from melonclaw.core.tracing import trace_config
from melonclaw.core.user_input import normalize_capabilities
from melonclaw.output.events import iter_research_events
from melonclaw.output.execution_projection import ExecutionProjection
from melonclaw.output.formatting import sanitize_text
from melonclaw.repository import (
    ApprovalBindingError,
    AssistantStateConflictError,
    AttachmentStateError,
    ConversationBusyError,
    ConversationNotFoundError,
    PreparedMessagePair,
    RequestConflictError,
    RequestRecord,
    UserContext,
)
from melonclaw.services.attachments import AttachmentService
from melonclaw.services.conversations import ConversationService
from melonclaw.services.environment_chat import (
    cleanup_environment_operation,
    parse_environment_chat,
    reject_environment_decisions,
)
from melonclaw.services.errors import (
    AgentExecutionError,
    RequestInProgressError,
)
from melonclaw.services.execution_finalize import (
    build_execution_agent_context,
    build_execution_genui_budget,
    latest_root_assistant_text,
    mark_execution_status,
    mark_interaction_recovery_required,
    release_execution,
    replay_event,
    resolve_final_assistant_content,
)
from melonclaw.services.execution_models import (
    PreparedExecution,
    build_pair_execution,
    build_replay_execution,
    resolve_selected_skills,
    stored_skill_id,
    with_selected_skills,
)
from melonclaw.services.genui_actions import UIActionSubmission, resolve_ui_action
from melonclaw.services.hitl import (
    aget_pending_approval,
    aget_pending_interaction,
    approval_batch_id_for,
    build_resume_command,
)
from melonclaw.services.knowledge_search import (
    KnowledgeSearchService,
    knowledge_ids,
    knowledge_turn_notice,
)
from melonclaw.services.mcp_chat_config import parse_chat_mcp
from melonclaw.services.pending import commit_completed, commit_pause, retry_pause
from melonclaw.services.preparation import prepare_context, recovery_lock
from melonclaw.services.result_index import extract_result_refs
from melonclaw.services.runtime import ChatRuntime
from melonclaw.services.tracing import trace_chat_execution


class ExecutionService:
    """处理消息幂等、会话锁、Agent 执行和最终状态落库。"""
    def __init__(
        self,
        runtime: ChatRuntime,
        conversations: ConversationService,
        *,
        attachments: AttachmentService | None = None,
    ) -> None:
        self.runtime = runtime
        self.conversations = conversations
        self.attachments = attachments or AttachmentService(runtime, conversations)
    async def prepare_message(
        self,
        conversation_id: UUID,
        user_id: str,
        request_id: str,
        content: str,
        model_id: str | None = None,
        skill_id: str | None = None,
        attachment_ids: list[UUID] | None = None,
        capabilities: list[str] | None = None,
        knowledge_base_ids: list[UUID] | None = None,
        *,
        preparation=None,
        ui_action: UIActionSubmission | None = None,
        on_new_request: Callable[[], Awaitable[None]] | None = None,
    ) -> PreparedExecution:
        """完成校验、幂等检查、抢锁和短事务消息落库后再返回流。"""

        storage = self.runtime.require_ready()
        selected_knowledge = knowledge_ids(knowledge_base_ids or [])
        normalized_capabilities = normalize_capabilities(capabilities)
        fingerprint = None
        clean_content, env_draft, mcp_drafts = "", None, []
        if ui_action is None:
            env_content, env_draft = parse_environment_chat(
                content.strip(), user_id=user_id, conversation_id=str(conversation_id), request_id=request_id,
            )
            clean_content, mcp_drafts = parse_chat_mcp(
                env_content, user_id=user_id, conversation_id=str(conversation_id), request_id=request_id,
            )
        elif content or attachment_ids:
            raise AgentExecutionError("表单提交不能附带聊天正文或附件。", status_code=422)
        else:
            fingerprint = ui_action.fingerprint(model_id, skill_id, selected_knowledge, normalized_capabilities)
        try:
            normalized_attachment_ids = [UUID(str(item)) for item in (attachment_ids or [])]
        except (TypeError, ValueError) as exc:
            raise AttachmentStateError("附件 ID 无效。", "invalid_attachment_id") from exc
        if ui_action is None and not clean_content and not normalized_attachment_ids:
            raise AttachmentStateError("消息正文和附件不能同时为空。", "message_empty")
        if len(clean_content) > 12000:
            raise ValueError("消息不能超过 12000 个字符。")
        preparation = preparation or await prepare_context(self.conversations, conversation_id, user_id, storage=storage)
        context, conversation, project = preparation.user, preparation.conversation, preparation.project

        existing = await storage.find_request(
            conversation_id,
            context.user_id,
            request_id,
        )
        if existing is not None:
            # 幂等重试沿用第一次请求实际绑定的模型和客户端能力。
            return await self._prepare_existing_request(
                conversation_id,
                context,
                request_id,
                clean_content,
                existing,
                skill_id=skill_id,
                attachment_ids=normalized_attachment_ids,
                knowledge_base_ids=selected_knowledge,
                ui_action_fingerprint=fingerprint,
                conversation=conversation,
                project=project,
            )

        if on_new_request is not None:
            await on_new_request()

        lock_connection = await storage.try_advisory_lock(conversation_id)
        if lock_connection is None:
            raise ConversationBusyError("当前会话正在处理另一条消息，请稍候。")
        try:
            # 抢锁后再次检查，覆盖两个请求同时完成首次检查的竞态。
            existing = await storage.find_request(
                conversation_id,
                context.user_id,
                request_id,
            )
            if existing is not None:
                # 该分支的锁由 _prepare_existing_request 接管，包括异常释放。
                existing_lock = lock_connection
                lock_connection = None
                return await self._prepare_existing_request(
                    conversation_id,
                    context,
                    request_id,
                    clean_content,
                    existing,
                    skill_id=skill_id,
                    attachment_ids=normalized_attachment_ids,
                    knowledge_base_ids=selected_knowledge,
                    ui_action_fingerprint=fingerprint,
                    lock_connection=existing_lock,
                    conversation=conversation,
                    project=project,
                )
            ui_action_label: str | None = None
            if ui_action is not None:
                clean_content, ui_action_label = await resolve_ui_action(
                    storage, conversation_id, context.user_id, ui_action
                )
            if selected_knowledge:
                await KnowledgeSearchService(storage, self.runtime.settings).validate_selection(context.user_id, selected_knowledge)
            agent = await self.runtime.agent_for_conversation(
                conversation, project, model_id, normalized_capabilities, user_context=context
            )
            model = agent.resolved_model
            if skill_id and not any(item["id"] == skill_id for item in agent.skill_references):
                raise ValueError("选择的技能已不可用，请重新选择。")
            from melonclaw.services.task_chat import TaskChatService
            task_context = {}
            if conversation.get("task_id"):
                task_context.update(await TaskChatService(self.runtime).history_selection(
                    context.user_id, conversation_id, model, clean_content,
                ))
            pending_interaction, stale = await asyncio.gather(
                aget_pending_interaction(
                    agent.graph,
                    self.runtime.conversation_config(conversation_id),
                ),
                storage.get_incomplete_assistant(
                    conversation_id,
                    context.user_id,
                ),
            )
            if pending_interaction and ui_action is not None:
                raise ConversationBusyError("请先处理当前会话待审批或待回答的请求。")
            if pending_interaction:
                raise ValueError("当前对话正在等待人工交互，请先处理待处理请求。")
            if stale is not None:
                # 能取得会话锁说明旧执行已经不再运行，此时才安全收敛遗留状态。
                try:
                    await storage.update_assistant(
                        conversation_id,
                        UUID(stale["id"]),
                        status="failed",
                        error_code=(
                            "stale_pending"
                            if stale["status"] == "pending"
                            else "stale_interrupted"
                        ),
                        expected_status=stale["status"],
                    )
                except AssistantStateConflictError:
                    # 状态已经由持锁执行收敛；不要用旧快照覆盖它。
                    pass
            display_metadata: dict[str, Any] | None = None
            if skill_id:
                pinned = next((item for item in agent.skill_references if item["id"] == skill_id), None)
                if pinned is None:
                    raise ValueError("选择的技能已不可用，请重新选择。")
                display_metadata = {"skill": dict(pinned)}
            display_metadata = display_metadata or {}
            display_metadata["skill_catalog"] = [dict(item) for item in agent.skill_references]
            display_metadata["knowledge_base_ids"] = list(selected_knowledge)
            display_metadata.update(task_context)
            if ui_action is not None:
                display_metadata["ui_action_fingerprint"] = fingerprint
                display_metadata["ui_action"] = ui_action.reference()
            if normalized_capabilities:
                # 能力随消息落库：恢复执行要沿用提问那一轮的同一份能力。
                display_metadata = display_metadata or {}
                display_metadata["capabilities"] = list(normalized_capabilities)
            if self.runtime.settings is None:
                raise RuntimeError("运行配置尚未加载。")
            environment = None
            if env_draft:
                display_metadata["environment_operation_id"] = env_draft["id"]
                environment = await self.runtime.environment_provider.prepare_input(env_draft, context)
            if mcp_drafts:
                display_metadata["has_mcp_draft"] = True
            pair = await storage.create_message_pair(
                conversation_id,
                context.user_id,
                UUID(project["id"]) if project is not None else None,
                request_id,
                clean_content,
                attachment_ids=normalized_attachment_ids,
                model_id=model.profile_id,
                model_provider=model.provider,
                model_name=model.model_name,
                model_display_name=model.display_name,
                model_supports_image="image" in model.input_modalities,
                max_attachment_count=self.runtime.settings.attachment_max_per_message,
                max_total_bytes=self.runtime.settings.attachment_max_total_bytes,
                user_display_metadata=display_metadata,
                task_context=task_context,
                resource_drafts=(context, environment, mcp_drafts) if environment or mcp_drafts else None,
            )
            return self._execution_from_pair(
                conversation_id,
                context,
                pair,
                lock_connection,
                agent,
                conversation,
                project,
                model,
                run_id=str(uuid4()),
                worker_id=self.runtime.worker_id,
                skill_id=skill_id,
                attachments=list(pair.attachments),
                ui_action_input=ui_action.agent_input(action_label=ui_action_label) if ui_action else None,
            )
        except BaseException:
            # Agent 构建也在持锁区内；请求取消同样必须释放连接级会话锁。
            if lock_connection is not None:
                await storage.release_advisory_lock(lock_connection, conversation_id)
            raise

    async def _prepare_existing_request(
        self,
        conversation_id: UUID,
        context: UserContext,
        request_id: str,
        content: str,
        existing: RequestRecord,
        *,
        skill_id: str | None,
        attachment_ids: list[UUID],
        knowledge_base_ids: tuple[str, ...] = (),
        ui_action_fingerprint: str | None = None,
        lock_connection: AsyncConnection | None = None,
        conversation: dict[str, Any],
        project: dict[str, Any] | None,
    ) -> PreparedExecution:
        storage = self.runtime.require_ready()
        def matches(record: RequestRecord) -> bool:
            metadata = record.user_message.get("display_metadata", {})
            stored_fingerprint = metadata.get("ui_action_fingerprint")
            if ui_action_fingerprint is not None or stored_fingerprint is not None:
                return ui_action_fingerprint == stored_fingerprint
            return (
                record.content == content and self._stored_skill_id(record.user_message) == skill_id
                and tuple(str(item) for item in attachment_ids) == record.attachment_ids
                and tuple(metadata.get("knowledge_base_ids", [])) == knowledge_base_ids
            )

        if not matches(existing):
            if lock_connection is not None:
                await storage.release_advisory_lock(lock_connection, conversation_id)
            raise RequestConflictError("相同 request_id 已存在，但消息正文、技能、附件、知识库选择或表单操作与首次请求不同。")
        assistant = existing.assistant_message
        status = assistant["status"]
        if status == "pending":
            if lock_connection is None:
                lock_connection = await storage.try_advisory_lock(conversation_id)
                if lock_connection is None:
                    raise RequestInProgressError("该 request_id 正在执行中，请稍候查询历史。")
            try:
                # 拿到锁后重新读取，避免原执行刚好已提交终态。
                latest = await storage.find_request(
                    conversation_id,
                    context.user_id,
                    request_id,
                )
                if latest is None:
                    raise ConversationNotFoundError
                if not matches(latest):
                    raise RequestConflictError("相同 request_id 已存在，但消息正文、技能、附件、知识库选择或表单操作与首次请求不同。")
                assistant = latest.assistant_message
                status = assistant["status"]
                if status == "pending":
                    try:
                        assistant = await storage.update_assistant(
                            conversation_id,
                            UUID(assistant["id"]),
                            status="failed",
                            error_code="stale_pending",
                            expected_status="pending",
                        )
                    except AssistantStateConflictError:
                        # 即使锁外存在异常旧执行，CAS 失败后也只回放最新状态。
                        refreshed = await storage.find_request(
                            conversation_id,
                            context.user_id,
                            request_id,
                        )
                        if refreshed is None:
                            raise ConversationNotFoundError
                        assistant = refreshed.assistant_message
                        if assistant["status"] == "pending":
                            raise
            finally:
                await storage.release_advisory_lock(lock_connection, conversation_id)
            return self._replay_execution(
                conversation_id,
                context,
                assistant,
                conversation,
                project,
                user_message=existing.user_message,
                skill_id=skill_id,
                attachments=list(existing.attachments),
            )
        if lock_connection is not None:
            # 已完成/失败/取消的幂等重试不需要占用会话锁。
            await storage.release_advisory_lock(lock_connection, conversation_id)
        return self._replay_execution(
            conversation_id,
            context,
            assistant,
            conversation,
            project,
            user_message=existing.user_message,
            skill_id=skill_id,
            attachments=list(existing.attachments),
        )

    @staticmethod
    def _stored_skill_id(user_message: dict[str, Any]) -> str | None:
        return stored_skill_id(user_message)

    def _replay_execution(
        self,
        conversation_id: UUID,
        context: UserContext,
        assistant: dict[str, Any],
        conversation: dict[str, Any],
        project: dict[str, Any] | None,
        *,
        user_message: dict[str, Any] | None = None,
        skill_id: str | None,
        attachments: list[dict[str, Any]] | None = None,
    ) -> PreparedExecution:
        return build_replay_execution(
            conversation_id=conversation_id,
            context=context,
            assistant=assistant,
            conversation=conversation,
            project=project,
            workdir_path=str(self.runtime.workspace_dir(conversation, project)),
            worker_id=self.runtime.worker_id,
            config=self.runtime.conversation_config(conversation_id),
            user_message=user_message,
            skill_id=skill_id,
            attachments=attachments,
        )

    def _execution_from_pair(
        self,
        conversation_id: UUID,
        context: UserContext,
        pair: PreparedMessagePair,
        lock_connection: AsyncConnection,
        agent: BuiltAgent,
        conversation: dict[str, Any],
        project: dict[str, Any] | None,
        model: ResolvedModel,
        *,
        run_id: str,
        worker_id: str,
        skill_id: str | None,
        attachments: list[dict[str, Any]] | None = None,
        ui_action_input: str | None = None,
    ) -> PreparedExecution:
        return build_pair_execution(
            conversation_id=conversation_id,
            context=context,
            pair=pair,
            lock_connection=lock_connection,
            agent=agent,
            project=project,
            workdir_path=str(self.runtime.workspace_dir(conversation, project)),
            model=model,
            run_id=run_id,
            worker_id=worker_id,
            config=ChatRuntime.conversation_config(conversation_id),
            skill_id=skill_id,
            attachments=attachments,
            ui_action_input=ui_action_input,
        )

    async def prepare_approval(
        self,
        conversation_id: UUID,
        user_id: str,
        decisions: Any,
        *,
        approval_batch_id: UUID,
        assistant_message_id: UUID,
        user_context=None,
    ) -> tuple[PreparedExecution, Any]:
        storage = self.runtime.require_ready()
        await prepare_context(self.conversations, conversation_id, user_id, user_context, storage=storage)
        async with recovery_lock(storage, conversation_id) as lease:
            preparation = await prepare_context(self.conversations, conversation_id, user_id, storage=storage)
            context, conversation, project = preparation.user, preparation.conversation, preparation.project
            assistant = await storage.get_incomplete_assistant(
                conversation_id,
                context.user_id,
            )
            if assistant is None:
                raise ValueError("找不到等待审批的业务消息记录。")
            if str(assistant["id"]) != str(assistant_message_id):
                raise ApprovalBindingError
            request_record = await storage.find_request(
                conversation_id,
                context.user_id,
                assistant["request_id"],
            )
            agent = await self.runtime.agent_for_conversation(
                conversation,
                project,
                (assistant.get("model") or {}).get("id"),
                self.runtime.capabilities_for_message(
                    request_record.user_message if request_record is not None else None
                ), user_context=context, restoring=True,
            )
            model = agent.resolved_model
            pending = await aget_pending_approval(
                agent.graph,
                self.runtime.conversation_config(conversation_id),
            )
            if pending is None:
                raise ValueError("当前没有等待处理的审批请求。")
            expected_batch_id = approval_batch_id_for(
                pending,
                assistant_message_id=str(assistant["id"]),
            )
            if str(approval_batch_id) != expected_batch_id:
                raise ApprovalBindingError
            command = build_resume_command(pending, decisions)
            card = await storage.pending_for_history(conversation_id, context.user_id)
            if not card or card["payload"].get("approval_batch_id") != expected_batch_id:
                raise ApprovalBindingError
            await reject_environment_decisions(storage, pending, command, context.user_id, conversation_id)
            return lease.handoff((
                PreparedExecution(
                    conversation_id=conversation_id,
                    project_id=UUID(project["id"]) if project is not None else None,
                    project_name=project["name"] if project is not None else None,
                    workdir_path=str(self.runtime.workspace_dir(conversation, project)),
                    user_id=context.user_id,
                    tenant_id=context.tenant_id,
                    tenant_name=context.tenant_name_zh,
                    tenant_role=context.tenant_role,
                    tenant_status=context.tenant_status,
                    request_id=assistant["request_id"],
                    run_id=str(uuid4()),
                    worker_id=self.runtime.worker_id,
                    config=self.runtime.conversation_config(conversation_id),
                    assistant_message_id=UUID(assistant["id"]),
                    agent=agent,
                    model=model,
                    lock_connection=lease.connection,
                    content=assistant["content"],
                    resuming=True,
                    approval_batch_id=approval_batch_id,
                    user_message_id=UUID(request_record.user_message["id"]) if request_record else None,
                    skill_id=self._stored_skill_id(request_record.user_message) if request_record else None,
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
            ))

    async def stream_execution(
        self,
        execution: PreparedExecution,
        *,
        agent_input: Any | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        projection = ExecutionProjection(
            execution.conversation_id, execution.assistant_message_id, execution.run_id,
            steps=execution.execution_snapshot.get("steps"), ui_specs=execution.ui_specs,
            preparation_ms=execution.preparation_duration_ms, timings=execution.execution_snapshot.get("timings"),
            events=execution.execution_snapshot.get("observations"),
        )
        async with aclosing(trace_chat_execution(
            self.runtime, execution, self._stream_execution(execution, projection, agent_input=agent_input),
        )) as events:
            async for event in events:
                item = projection.accept(event, projected=True)
                if item is not None:
                    yield item.wire()

    async def _stream_execution(self, execution, projection, *, agent_input=None):
        """发送业务事件；数据库最终状态先提交，再发送 completed。"""

        storage = self.runtime.require_ready()
        agent = execution.agent
        trace = projection.trace
        transcript = projection.steps
        started_at = perf_counter()
        base_duration_ms = execution.execution_duration_ms or 0
        finished = False
        saving_snapshot = False
        pause = None

        def elapsed_duration_ms() -> int:
            return base_duration_ms + int((perf_counter() - started_at) * 1000)

        try:
            yield {
                "type": "message_started",
                "conversation_id": str(execution.conversation_id),
                "request_id": execution.request_id,
                **({"user_content": execution.content} if execution.is_ui_action and execution.content else {}),
                "user_message_id": (
                    str(execution.user_message_id)
                    if execution.user_message_id
                    else None
                ),
                "message_id": str(execution.assistant_message_id),
                "resuming": execution.resuming,
                "model": execution.model.public_dict(),
                "attachments": execution.attachments,
                "task_context": execution.task_context,
                "preparation_duration_ms": execution.preparation_duration_ms,
            }
            if execution.replay_message is not None:
                yield replay_event(execution.replay_message, execution.request_id)
                yield {"type": "done", "replayed": True}
                finished = True
                return

            if agent is None:
                raise AgentExecutionError("执行 Agent 尚未初始化。")

            if execution.approval_batch_id and not await storage.transition_approval(
                execution.conversation_id, execution.assistant_message_id, execution.approval_batch_id,
            ):
                raise ApprovalBindingError
            described = await KnowledgeSearchService(
                self.runtime.require_ready(), self.runtime.settings,
            ).describe_selection(execution.user_id, execution.knowledge_base_ids)
            knowledge_note = knowledge_turn_notice(described)
            selected_skills = resolve_selected_skills(
                execution.skill_id, agent.skill_references, resuming=execution.resuming,
            )
            if selected_skills == ():
                raise AgentExecutionError("选择的技能已不可用，请重新选择。", status_code=409)
            if agent_input is None:
                agent_input = {"messages": [{
                    "id": str(execution.user_message_id), "role": "user",
                    "content": execution.ui_action_input or execution.content,
                }]}
            run_config = with_selected_skills(trace_config(execution.config), selected_skills)
            genui_budget = await build_execution_genui_budget(execution, agent.graph)

            async for event in iter_research_events(
                agent.graph,
                agent_input,
                run_config,
                usage_enabled=agent.usage_enabled,
                context=build_execution_agent_context(
                    execution,
                    knowledge_note=knowledge_note,
                    selected_skills=selected_skills,
                    genui_budget=genui_budget,
                ),
                assistant_message_id=str(execution.assistant_message_id),
                run_id=execution.run_id,
                projector=transcript,
            ):
                yield event

            pending = await aget_pending_interaction(agent.graph, execution.config)
            display_metadata = {}
            if pending:
                pause = dict(
                    pending=pending, display_metadata=display_metadata,
                    execution_snapshot=projection.freeze(status="interrupted"),
                    ui_specs=transcript.ui_specs, execution_duration_ms=elapsed_duration_ms(),
                )
                saving_snapshot = True
                event = await commit_pause(
                    storage, execution, self.runtime.settings,
                    expected_status=self._expected_assistant_status(execution), **pause,
                )
                saving_snapshot = False
                yield {**event, "execution_snapshot": pause["execution_snapshot"],
                       "ui_specs": pause["ui_specs"], "execution_duration_ms": pause["execution_duration_ms"]}
                finished = True
                return

            final_content = await latest_root_assistant_text(
                agent.graph,
                execution.config,
            )
            if not final_content:
                final_content = transcript.visible_content().strip()
            final_content = sanitize_text(
                resolve_final_assistant_content(final_content, transcript.ui_specs)
            )
            if not final_content:
                raise AgentExecutionError("Agent 未返回可保存的助手回复。")
            execution_snapshot = projection.freeze(
                status="completed",
                final_content=final_content,
            )
            artifacts = extract_result_refs(final_content, ui_specs=transcript.ui_specs)
            saving_snapshot = True
            saved = await commit_completed(
                storage, execution,
                content=final_content,
                status="completed",
                artifact_refs=artifacts,
                execution_snapshot=execution_snapshot,
                ui_specs=transcript.ui_specs,
                execution_duration_ms=elapsed_duration_ms(),
                display_metadata=display_metadata,
                expected_status=self._expected_assistant_status(execution),
            )
            saving_snapshot = False
            yield {
                "type": "completed",
                "message_id": saved["id"],
                "request_id": execution.request_id,
                "content": saved["content"],
                # completed 是终态对账帧：即使浏览器漏掉了前面的增量事件，
                # 也能用数据库已提交的完整快照恢复中间 AIMessage、工具调用和可视化卡片。
                "execution_snapshot": saved["execution_snapshot"],
                "ui_specs": saved["ui_specs"],
                "artifacts": artifacts,
                "execution_duration_ms": saved.get("execution_duration_ms"),
            }
            yield {"type": "done", "message_id": saved["id"]}
            finished = True
        except (asyncio.CancelledError, GraphDrained) as exc:
            drained = isinstance(exc, GraphDrained)
            if execution.environment_operation_id:
                await cleanup_environment_operation(storage, execution.environment_operation_id, execution.user_id, execution.conversation_id)
            trace.close()
            await mark_interaction_recovery_required(
                self.runtime.storage,
                execution.conversation_id,
                execution.user_interaction_id,
            )
            saved = await mark_execution_status(
                self.runtime.storage,
                execution,
                expected_status=self._expected_assistant_status(execution),
                status="cancelled",
                error_code="server_shutdown" if drained else "request_cancelled",
                execution_snapshot=None if saving_snapshot else projection.freeze(status="cancelled"),
                ui_specs=None if saving_snapshot else transcript.ui_specs,
                execution_duration_ms=elapsed_duration_ms(),
            )
            if not drained:
                raise
            yield {"type": "message_status", "message_id": str(execution.assistant_message_id),
                   "status": "cancelled", **terminal_fields(saved)}
        except Exception as exc:  # noqa: BLE001 - 保存失败状态后发送安全错误
            trace.close()
            error_code = "assistant_snapshot_save_failed" if saving_snapshot else execution_error_code(exc)
            await mark_interaction_recovery_required(
                self.runtime.storage,
                execution.conversation_id,
                execution.user_interaction_id,
            )
            saved = await mark_execution_status(
                self.runtime.storage,
                execution,
                expected_status=self._expected_assistant_status(execution),
                status="failed",
                error_code=error_code,
                reconcile=pause is not None and not execution.user_interaction_id,
                # A failed commit cannot turn new previews into saved cards via the failure update.
                execution_snapshot=None if saving_snapshot else projection.freeze(status="failed"),
                ui_specs=None if saving_snapshot else transcript.ui_specs,
                execution_duration_ms=elapsed_duration_ms(),
            )
            if pause and saving_snapshot and not execution.user_interaction_id:
                await retry_pause(storage, execution, self.runtime.settings, pause)
            yield {
                "type": "error",
                "message": execution_error_message(error_code) or sanitize_text(str(exc)) or "助手运行失败，请稍后重试。",
                "message_id": str(execution.assistant_message_id),
                "error_code": error_code,
                **terminal_fields(saved),
            }
        finally:
            if not finished and execution.replay_message is None:
                # 连接在未完成流的异常路径也必须释放；状态已在上面的异常分支处理。
                pass
            await release_execution(self.runtime.storage, execution)

    @staticmethod
    def _expected_assistant_status(execution: PreparedExecution) -> str:
        """返回本次执行被允许推进的状态，作为数据库 CAS 条件。"""

        return "interrupted" if execution.resuming else "pending"


def terminal_fields(saved):
    if not saved:
        return {}
    return {key: saved[key] for key in ("execution_snapshot", "ui_specs", "execution_duration_ms") if key in saved}
