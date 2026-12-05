"""聊天执行准备结果；不携带任务报告正文。"""
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncConnection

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
    agent: Any | None
    model: ResolvedModel
    lock_connection: AsyncConnection | None = None
    user_message_id: UUID | None = None
    content: str = ""
    skill_id: str | None = None
    knowledge_base_ids: tuple[str, ...] = ()
    environment_operation_id: str | None = None
    has_mcp_draft: bool = False
    user_interaction_id: UUID | None = None
    resuming: bool = False
    replay_message: dict[str, Any] | None = None
    assistant_steps: list[dict[str, Any]] = field(default_factory=list)
    execution_duration_ms: int | None = None
    preparation_duration_ms: int = 0
    timings: dict[str, Any] | None = None
    display_events: list[dict[str, Any]] = field(default_factory=list)
    attachments: list[dict[str, Any]] = field(default_factory=list)
    task_context: dict[str, Any] = field(default_factory=dict)
    released: bool = False


def resolve_selected_skills(
    skill_id: str | None,
    skill_references: list[dict[str, Any]],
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

