"""GenUI 单业务用户消息尝试预算、入库前凭据/体积守卫与拒绝拦截中间件。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelRequest, ModelResponse, ToolCallRequest
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.types import Command

from melonclaw.core.genui_budget import (
    GENUI_REJECTED_MARKER,
    GENUI_TOOL_NAMES,
    MAX_ATTEMPTS_PER_USER_MESSAGE,
    GenUIMessageBudget,
    rejected_reason_message,
)
from melonclaw.core.genui_guard import sanitize_model_response
from melonclaw.core.tool_catalog import selection_turn
from melonclaw.core.tool_redaction import build_tool_result_secret_detector


class GenUIAttemptBudgetMiddleware(AgentMiddleware):
    """在参数解析前按 user_message_id 核定尝试上限，并在入库 Checkpoint 前清洗 GenUI 调用。"""

    def __init__(
        self,
        *,
        max_attempts: int = MAX_ATTEMPTS_PER_USER_MESSAGE,
        known_secrets: Iterable[str] = (),
        scrub_model_response: bool = True,
    ) -> None:
        super().__init__()
        self._max_attempts = max_attempts
        self._detector = build_tool_result_secret_detector(known_secrets)
        self._scrub_model_response = scrub_model_response
        self._fallback_budgets: dict[str, GenUIMessageBudget] = {}

    def _resolve_budget(self, state: Mapping[str, Any], runtime: Any) -> tuple[str, GenUIMessageBudget]:
        context = getattr(runtime, "context", None)
        turn = selection_turn(state, context) or "default-turn"
        budget = getattr(context, "genui_budget", None)
        if isinstance(budget, GenUIMessageBudget):
            return turn, budget
        fallback = self._fallback_budgets.get(turn)
        if fallback is None:
            assistant_id = str(getattr(context, "assistant_message_id", "") or turn)
            fallback = GenUIMessageBudget(
                assistant_message_id=assistant_id,
                user_message_id=turn,
                max_attempts=self._max_attempts,
            )
            self._fallback_budgets[turn] = fallback
            # 防止独立测试无 context 时无限增长
            if len(self._fallback_budgets) > 64:
                oldest = next(iter(self._fallback_budgets))
                self._fallback_budgets.pop(oldest, None)
        return turn, fallback

    def before_agent(self, state, runtime):
        turn, budget = self._resolve_budget(state, runtime)
        messages = state.get("messages", ()) if isinstance(state, Mapping) else ()
        budget.hydrate_attempts_from_messages(messages, turn)
        return None

    async def abefore_agent(self, state, runtime):
        return self.before_agent(state, runtime)

    def wrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], ModelResponse[Any]],
    ) -> ModelResponse[Any] | AIMessage:
        response = handler(request)
        return sanitize_model_response(response, self._detector) if self._scrub_model_response else response

    async def awrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], Awaitable[ModelResponse[Any]]],
    ) -> ModelResponse[Any] | AIMessage:
        response = await handler(request)
        return sanitize_model_response(response, self._detector) if self._scrub_model_response else response

    def _check_before_parse(self, request: ToolCallRequest) -> ToolMessage | None:
        tool_call = request.tool_call
        name = str(tool_call.get("name") or "")
        if name not in GENUI_TOOL_NAMES:
            return None
        call_id = str(tool_call.get("id") or "")
        turn, budget = self._resolve_budget(request.state, request.runtime)
        messages = request.state.get("messages", ()) if isinstance(request.state, Mapping) else ()
        budget.hydrate_attempts_from_messages(messages, turn, include_pending=False)
        if not budget.record_attempt(turn, call_id):
            return ToolMessage(
                tool_call_id=call_id,
                name=name,
                status="error",
                content=(
                    f"GENUI_ATTEMPT_LIMIT_EXCEEDED: 本条消息的可视化界面尝试已达上限"
                    f"（{budget.max_attempts} 次），请改用普通 Markdown 或文件交付。"
                ),
                artifact=None,
            )
        args = tool_call.get("args")
        if isinstance(args, Mapping) and GENUI_REJECTED_MARKER in args:
            code = str(args.get(GENUI_REJECTED_MARKER) or "GENUI_REDACTED_INPUT")
            return ToolMessage(
                tool_call_id=call_id,
                name=name,
                status="error",
                content=rejected_reason_message(code),
                artifact=None,
            )
        return None

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        rejected = self._check_before_parse(request)
        if rejected is not None:
            return rejected
        return handler(request)

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        rejected = self._check_before_parse(request)
        if rejected is not None:
            return rejected
        return await handler(request)


__all__ = ["GenUIAttemptBudgetMiddleware"]
