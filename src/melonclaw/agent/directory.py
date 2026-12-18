"""只接收服务端装配的工具。展示方式不影响底层权限和审批。"""
from dataclasses import dataclass

from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool

from melonclaw.agent.profile import AgentProfile
from melonclaw.core.config import Settings
from melonclaw.core.task_policy import TaskRunControl
from melonclaw.core.tool_catalog import (
    ENVIRONMENT_TOOL_NAMES,
    FIND_TOOLS_NAME,
    MCP_INSTALL_TOOL_NAMES,
    SKILL_INSTALL_TOOL_NAMES,
    TASK_CONFIGURATION_TOOL_NAMES,
)
from melonclaw.middleware.skill_refresh import build_authorized_skill_tool_resolver
from melonclaw.middleware.tool_selection import DirectToolsMiddleware, ToolPoolMiddleware
from melonclaw.tool.tool_discovery import build_tool_discovery
from melonclaw.tool.tools import MCP_CATALOG_TOOL_NAME

FIXED_TOOLS = (
    ENVIRONMENT_TOOL_NAMES | MCP_INSTALL_TOOL_NAMES | SKILL_INSTALL_TOOL_NAMES | TASK_CONFIGURATION_TOOL_NAMES
    | {"internet_search", "web_fetch", MCP_CATALOG_TOOL_NAME, "read_task_history", "complete_task"}
)


@dataclass(frozen=True)
class ToolDirectory:
    tools: tuple[BaseTool, ...]
    candidates: tuple[BaseTool, ...]
    pool: ToolPoolMiddleware | None

    @property
    def discovery(self) -> bool:
        return self.pool is not None

    def middleware(self):
        return self.pool if self.discovery else DirectToolsMiddleware()

    def resolver(self):
        return build_authorized_skill_tool_resolver(self.candidates)


def build_directory(
    tools: list[BaseTool], profile: AgentProfile, model: BaseChatModel, settings: Settings,
    *, allowed: frozenset[str] | None = None, control: TaskRunControl | None = None,
) -> ToolDirectory:
    if settings.tool_pool_size < 1:
        raise ValueError("工具池容量必须为正数。")
    by_name = {}
    for tool in tools:
        name = tool.name
        if name in profile.excluded or (allowed is not None and name not in allowed):
            continue
        if not name.strip() or name == FIND_TOOLS_NAME or by_name.setdefault(name, tool) is not tool:
            raise ValueError("工具名称为空、重复或使用保留名称。")
    fixed = [t for name, t in by_name.items() if name in FIXED_TOOLS]
    candidates = [t for name, t in by_name.items() if name not in FIXED_TOOLS]
    pool = None
    if len(candidates) > settings.tool_pool_size:
        fixed.append(build_tool_discovery(settings.tool_selection_max_requests))
        pool = ToolPoolMiddleware(
            model=model, catalog_tools=candidates, pool_size=settings.tool_pool_size,
            selection_size=settings.tool_selection_size, max_requests=settings.tool_selection_max_requests,
            timeout_seconds=settings.tool_selection_timeout_seconds, control=control,
            scope=f"{profile.scene}/{profile.scope}",
        )
    return ToolDirectory(tuple(fixed + candidates), tuple(candidates), pool)
