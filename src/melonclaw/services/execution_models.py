"""聊天执行准备结果；不携带任务报告正文。"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncConnection

from melonclaw.agent.profile import BuiltAgent
from melonclaw.core.model_catalog import ResolvedModel


@dataclass
class PreparedExecution:
    """准备阶段完成后的执行句柄。锁连接会一直持有到流结束。"""

    conversation_id: UUID
    project_id: UUID | None
    project_name: str | None
    workdir_path: str
    user_id: str
    tenant_id: str
    tenant_name: str
    tenant_role: str
    tenant_status: str
    request_id: str
    run_id: str
    worker_id: str
    config: dict[str, Any]
    assistant_message_id: UUID
    agent: BuiltAgent | None
    model: ResolvedModel | ReplayModel
    lock_connection: AsyncConnection | None = None
    user_message_id: UUID | None = None
    content: str = ""
    ui_action_input: str | None = None
    is_ui_action: bool = False
    skill_id: str | None = None
    knowledge_base_ids: tuple[str, ...] = ()
    environment_operation_id: str | None = None
    has_mcp_draft: bool = False
    approval_batch_id: UUID | None = None
    user_interaction_id: UUID | None = None
    resuming: bool = False
    replay_message: dict[str, Any] | None = None
    execution_snapshot: dict[str, Any] = field(default_factory=dict)
    ui_specs: list[dict[str, Any]] = field(default_factory=list)
    execution_duration_ms: int | None = None
    preparation_duration_ms: int = 0
    attachments: list[dict[str, Any]] = field(default_factory=list)
    task_context: dict[str, Any] = field(default_factory=dict)
    released: bool = False


def stored_skill_id(user_message: dict[str, Any] | None) -> str | None:
    metadata = (user_message or {}).get("display_metadata")
    if not isinstance(metadata, dict):
        return None
    selected = metadata.get("skill")
    if not isinstance(selected, dict):
        return None
    value = selected.get("id")
    return value if isinstance(value, str) and value else None


@dataclass(frozen=True)
class ReplayModel:
    """终态请求仅展示原消息快照，不解析凭据。"""
    snapshot: dict[str, Any]

    @property
    def profile_id(self):
        return self.snapshot.get("id", "")

    def public_dict(self):
        return dict(self.snapshot)


def build_replay_execution(
    *,
    conversation_id: UUID,
    context: Any,
    assistant: dict[str, Any],
    conversation: dict[str, Any],
    project: dict[str, Any] | None,
    workdir_path: str,
    worker_id: str,
    config: dict[str, Any],
    user_message: dict[str, Any] | None = None,
    skill_id: str | None = None,
    attachments: list[dict[str, Any]] | None = None,
) -> PreparedExecution:
    user_meta = (user_message or {}).get("display_metadata") or {}
    is_ui_action = bool(isinstance(user_meta, dict) and user_meta.get("ui_action"))
    return PreparedExecution(
        conversation_id=conversation_id,
        project_id=UUID(project["id"]) if project is not None else None,
        project_name=project["name"] if project is not None else None,
        workdir_path=workdir_path,
        user_id=context.user_id,
        tenant_id=context.tenant_id,
        tenant_name=context.tenant_name_zh,
        tenant_role=context.tenant_role,
        tenant_status=context.tenant_status,
        request_id=assistant["request_id"],
        run_id="",
        worker_id=worker_id,
        config=config,
        assistant_message_id=UUID(assistant["id"]),
        agent=None,
        model=ReplayModel(assistant.get("model") or {}),
        user_message_id=UUID(user_message["id"]) if user_message and user_message.get("id") else None,
        content=str(user_message.get("content") or "") if user_message else "",
        is_ui_action=is_ui_action,
        skill_id=skill_id,
        replay_message=assistant,
        execution_snapshot=dict(assistant["execution_snapshot"]),
        ui_specs=list(assistant.get("ui_specs") or []),
        attachments=attachments or [],
    )


def build_pair_execution(
    *,
    conversation_id: UUID,
    context: Any,
    pair: Any,
    lock_connection: AsyncConnection,
    agent: BuiltAgent,
    project: dict[str, Any] | None,
    workdir_path: str,
    model: ResolvedModel,
    run_id: str,
    worker_id: str,
    config: dict[str, Any],
    skill_id: str | None,
    attachments: list[dict[str, Any]] | None = None,
    ui_action_input: str | None = None,
) -> PreparedExecution:
    meta = pair.user_message.get("display_metadata", {})
    return PreparedExecution(
        conversation_id=conversation_id,
        project_id=UUID(project["id"]) if project is not None else None,
        project_name=project["name"] if project is not None else None,
        workdir_path=workdir_path,
        user_id=context.user_id,
        tenant_id=context.tenant_id,
        tenant_name=context.tenant_name_zh,
        tenant_role=context.tenant_role,
        tenant_status=context.tenant_status,
        request_id=pair.request_id,
        run_id=run_id,
        worker_id=worker_id,
        config=config,
        assistant_message_id=UUID(pair.assistant_message["id"]),
        agent=agent,
        model=model,
        user_message_id=UUID(pair.user_message["id"]),
        task_context={k: v for k, v in meta.items() if k in {"task_history"}},
        content=pair.user_message["content"],
        ui_action_input=ui_action_input,
        is_ui_action=ui_action_input is not None,
        knowledge_base_ids=tuple(meta.get("knowledge_base_ids", [])),
        environment_operation_id=meta.get("environment_operation_id"),
        has_mcp_draft=bool(meta.get("has_mcp_draft")),
        skill_id=skill_id,
        lock_connection=lock_connection,
        attachments=attachments or [],
        execution_snapshot=dict(pair.assistant_message["execution_snapshot"]),
        ui_specs=list(pair.assistant_message.get("ui_specs") or []),
    )


def resolve_selected_skills(
    skill_id: str | None,
    skill_references: Sequence[Mapping[str, Any]],
    *,
    resuming: bool,
) -> tuple[str, ...] | None:
    """解析本轮显式技能名称；首轮缺失返回 None 由调用方报错，恢复路径缺失仍保留原名以过滤为空目录。"""

    if not skill_id:
        return None
    pinned = next((item for item in skill_references if item["id"] == skill_id), None)
    if pinned is not None:
        return (str(pinned["name"]),)
    if not resuming:
        return ()
    return (skill_id.split(":", 1)[1] if ":" in skill_id else skill_id,)


def with_selected_skills(
    config: dict[str, Any],
    selected_skills: tuple[str, ...] | None,
) -> dict[str, Any]:
    """把本轮显式 Skill 写入请求副本的 configurable['skills']。"""

    if selected_skills is None:
        return config
    return {
        **config,
        "configurable": {**config.get("configurable", {}), "skills": list(selected_skills)},
    }

