"""不可变装配策略。请求身份、预算、选择与中断只放在运行上下文或图状态中。"""
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Literal

from langgraph.graph.state import CompiledStateGraph

from melonclaw.core.genui_catalog import GENUI_TOOL_NAMES
from melonclaw.core.model_catalog import ResolvedModel
from melonclaw.core.tool_catalog import (
    ENVIRONMENT_TOOL_NAMES,
    FIND_TOOLS_NAME,
    TASK_CONFIGURATION_TOOL_NAMES,
)


@dataclass(frozen=True)
class AgentProfile:
    scene: Literal["chat", "task"]
    scope: Literal["main", "subagent"]

    @property
    def chat(self) -> bool:
        return self.scene == "chat"

    @property
    def interactive(self) -> bool:
        return self.chat and self.scope == "main"

    def task_permissions(self, authorized: frozenset[str], *, discovery: bool) -> frozenset[str]:
        if self.chat:
            raise ValueError("任务白名单仅用于后台。")
        allowed = authorized - self.excluded - {FIND_TOOLS_NAME}
        return allowed | {FIND_TOOLS_NAME} if discovery else allowed

    @property
    def excluded(self) -> frozenset[str]:
        if self.scope == "main":
            return frozenset()
        if self.chat:
            return (ENVIRONMENT_TOOL_NAMES | TASK_CONFIGURATION_TOOL_NAMES | GENUI_TOOL_NAMES
                    | {"ask_user", "task", "eval", "compact_conversation"})
        return frozenset({"task", "complete_task"})


CHAT_MAIN = AgentProfile("chat", "main")
CHAT_CHILD = AgentProfile("chat", "subagent")
TASK_MAIN = AgentProfile("task", "main")
TASK_CHILD = AgentProfile("task", "subagent")


@dataclass(frozen=True)
class BuiltAgent:
    graph: CompiledStateGraph = field(repr=False)
    resolved_model: ResolvedModel = field(repr=False)
    usage_enabled: bool
    mcp_failed: bool
    skill_references: tuple[Mapping[str, Any], ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "skill_references", tuple(
            MappingProxyType(dict(ref)) for ref in self.skill_references
        ))
