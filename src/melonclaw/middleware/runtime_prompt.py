"""在整条 system_message 最末尾注入按用户/按天变化的运行时提示片段。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection
from datetime import date

from deepagents.middleware._prompt_caching import is_anthropic_chat_model
from deepagents.middleware._utils import append_to_system_message
from langchain.agents.middleware.types import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import SystemMessage

from melonclaw.core.prompts import build_dynamic_runtime_prompt

STATIC_CACHE_CONTROL = {"type": "ephemeral", "ttl": "5m"}


def _tag_static_prefix(request: ModelRequest) -> SystemMessage | None:
    """在静态系统提示块末尾添加 Anthropic 缓存断点，使前缀不受后续动态块/Skill 过滤影响。"""

    system_message = request.system_message
    if system_message is None or not is_anthropic_chat_model(request.model):
        return system_message
    content = system_message.content
    if isinstance(content, str):
        if not content:
            return system_message
        return SystemMessage(
            content=[{"type": "text", "text": content, "cache_control": dict(STATIC_CACHE_CONTROL)}]
        )
    if isinstance(content, list) and content:
        blocks = list(content)
        last = blocks[-1]
        if isinstance(last, dict):
            if "cache_control" in last:
                return system_message
            blocks[-1] = {**last, "cache_control": dict(STATIC_CACHE_CONTROL)}
        elif isinstance(last, str):
            blocks[-1] = {"type": "text", "text": last, "cache_control": dict(STATIC_CACHE_CONTROL)}
        else:
            return system_message
        return SystemMessage(content=blocks)
    return system_message


class StaticPromptCacheMiddleware(AgentMiddleware):
    """仅对 Anthropic 模型在静态提示末尾打缓存断点，位于动态尾部与 Skill 目录之前。"""

    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelResponse:
        tagged = _tag_static_prefix(request)
        if tagged is not request.system_message:
            request = request.override(system_message=tagged)
        return handler(request)

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        tagged = _tag_static_prefix(request)
        if tagged is not request.system_message:
            request = request.override(system_message=tagged)
        return await handler(request)


class RuntimePromptTailMiddleware(AgentMiddleware):
    """将当前用户的 MCP 服务清单与实时本地日期置于全部静态提示块之后。

    这样多用户共享或跨 0 点复用缓存 Agent 时，前段静态提示（基础指引、Skill、
    路由与 QuickJS 说明书）保持字节稳定，同时跨天调用也能拿到最新本地日期。
    """

    def __init__(
        self,
        mcp_server_names: Collection[str],
        *,
        date_provider: Callable[[], date] | None = None,
    ) -> None:
        super().__init__()
        self.mcp_server_names = tuple(sorted(mcp_server_names))
        self._date_provider = date_provider

    def _tail_prompt(self) -> str:
        today = self._date_provider() if self._date_provider is not None else None
        return build_dynamic_runtime_prompt(self.mcp_server_names, current_date=today)

    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelResponse:
        return handler(
            request.override(
                system_message=append_to_system_message(
                    request.system_message,
                    self._tail_prompt(),
                )
            )
        )

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        return await handler(
            request.override(
                system_message=append_to_system_message(
                    request.system_message,
                    self._tail_prompt(),
                )
            )
        )
