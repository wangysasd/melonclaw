"""运行级上下文。"""
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class AgentContext:
    """单次 Agent 调用的请求上下文，不写入共享全局状态。"""

    user_id: str
    tenant_id: str
    tenant_name: str
    user_message_id: str = ""
    assistant_message_id: str = ""
    conversation_id: str = ""
    project_id: str = ""
    project_name: str = ""
    workdir_path: str = ""
    agent_id: str = "quickstart-research-agent"
    installation_id: str = "local"
    request_id: str = ""
    run_id: str = ""
    worker_id: str = ""
    tenant_role: str = "member"
    tenant_status: str = "active"
    model_id: str = ""
    model_spec: str = ""
    memory_enabled: bool = False
    memory_admin: bool = False
    knowledge_base_ids: tuple[str, ...] = ()
    knowledge_turn_note: str = ""
    selected_skills: tuple[str, ...] | None = None
    has_environment_draft: bool = False
    has_mcp_draft: bool = False
    knowledge_search_counts: dict[str, int] = field(default_factory=dict)
    attachment_hydration_cache: dict[str, dict[str, Any]] = field(
        default_factory=dict, repr=False, compare=False,
    )
    genui_budget: Any = field(default=None, repr=False, compare=False)
