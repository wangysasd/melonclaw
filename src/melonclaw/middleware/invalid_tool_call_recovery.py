"""将模型返回的畸形工具调用（invalid_tool_calls）转为错误 ToolMessage 并回跳模型重试。"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from langchain.agents.middleware import AgentMiddleware, hook_config
from langchain_core.messages import AIMessage, ToolMessage

from melonclaw.core.genui_budget import (
    GENUI_REJECTED_MARKER,
    GENUI_TOOL_NAMES,
    GenUIMessageBudget,
    rejected_reason_message,
)
from melonclaw.core.tool_catalog import selection_turn

DEFAULT_MAX_INVALID_RECOVERIES_PER_TURN = 3


def _rejected_genui_code(raw_args: Any) -> str | None:
    if not isinstance(raw_args, str) or GENUI_REJECTED_MARKER not in raw_args:
        return None
    try:
        parsed = json.loads(raw_args)
    except (TypeError, ValueError):
        return None
    if isinstance(parsed, Mapping) and GENUI_REJECTED_MARKER in parsed:
        return str(parsed.get(GENUI_REJECTED_MARKER) or "GENUI_REDACTED_INPUT")
    return None


def _current_turn_slice(messages: Sequence[Any]) -> tuple[int, list[Any]]:
    """返回当前用户轮次（最后一条 HumanMessage 之后）的消息切片与起始索引。"""

    start = 0
    for idx in range(len(messages) - 1, -1, -1):
        msg = messages[idx]
        msg_type = (
            msg.get("role") or msg.get("type")
            if isinstance(msg, Mapping)
            else getattr(msg, "type", None)
        )
        if msg_type in {"human", "user"}:
            start = idx + 1
            break
    return start, list(messages[start:])


class InvalidToolCallRecoveryMiddleware(AgentMiddleware):
    """在 after_model 捕获未执行的 invalid_tool_calls，注入脱敏错误 ToolMessage 并回跳模型。

    LangChain ``create_agent`` 的 ``model_to_tools`` 边仅检查 ``AIMessage.tool_calls``；
    当模型生成畸形 JSON（如大载荷缺闭合括号）导致 ``tool_calls`` 为空且调用落入
    ``invalid_tool_calls`` 时，图会直接结束并触发空回复错误。本中间件在不超过单轮重试上限
    的前提下补发错误 ``ToolMessage`` 并 ``jump_to="model"``，让模型修正参数或降级为文本回复。
    """

    def __init__(
        self,
        *,
        max_recoveries_per_turn: int = DEFAULT_MAX_INVALID_RECOVERIES_PER_TURN,
    ) -> None:
        super().__init__()
        self._max_recoveries_per_turn = max(1, max_recoveries_per_turn)

    def _build_error_content(
        self,
        *,
        name: str,
        call_id: str,
        raw_args: Any,
        state: Mapping[str, Any],
        runtime: Any,
        messages: Sequence[Any],
        final_attempt: bool,
    ) -> str:
        if name in GENUI_TOOL_NAMES:
            context = getattr(runtime, "context", None)
            budget = getattr(context, "genui_budget", None)
            if isinstance(budget, GenUIMessageBudget):
                turn = selection_turn(state, context) or budget.user_message_id or "default-turn"
                budget.hydrate_attempts_from_messages(messages, turn, include_pending=False)
                if not budget.record_attempt(turn, call_id):
                    return (
                        f"GENUI_ATTEMPT_LIMIT_EXCEEDED: 本条消息的可视化界面尝试已达上限"
                        f"（{budget.max_attempts} 次），请改用普通 Markdown 或文件交付。"
                    )
            rejected_code = _rejected_genui_code(raw_args)
            if rejected_code is not None:
                return rejected_reason_message(rejected_code)
            if final_attempt:
                return (
                    "GENUI_INVALID_JSON: 工具参数多次未能生成合法 JSON，已达格式重试上限。"
                    "请勿继续调用可视化工具，直接用普通 Markdown 回复用户。"
                )
            return (
                "GENUI_INVALID_JSON: 工具参数不是合法 JSON（可能存在括号未闭合、转义错误或输出截断），"
                "调用未执行。请精简内容并输出完整合法的 JSON 后重试，或改用普通 Markdown 交付。"
            )

        if final_attempt:
            return (
                f"工具 {name} 的参数多次未能生成合法 JSON，已达格式重试上限。"
                "请勿继续调用该工具，直接基于已有信息用文本回复用户。"
            )
        return (
            f"工具 {name} 的参数不是合法 JSON（可能存在括号未闭合、转义错误或输出截断），"
            "调用未执行。请修正参数格式后重试。"
        )

    def _recover(self, state: Mapping[str, Any], runtime: Any) -> dict[str, Any] | None:
        messages = state.get("messages") if isinstance(state, Mapping) else None
        if not messages:
            return None
        _, turn_messages = _current_turn_slice(messages)
        if not turn_messages:
            return None

        last_ai_idx = -1
        for idx in range(len(turn_messages) - 1, -1, -1):
            if isinstance(turn_messages[idx], AIMessage):
                last_ai_idx = idx
                break
        if last_ai_idx < 0:
            return None

        ai_message = turn_messages[last_ai_idx]
        if not ai_message.invalid_tool_calls:
            return None

        answered_ids = {
            msg.tool_call_id
            for msg in turn_messages[last_ai_idx + 1 :]
            if isinstance(msg, ToolMessage) and msg.tool_call_id
        }
        unanswered = [
            inv
            for inv in ai_message.invalid_tool_calls
            if isinstance(inv, Mapping)
            and inv.get("id")
            and str(inv.get("id")) not in answered_ids
        ]
        if not unanswered:
            return None

        prior_invalid_batches = sum(
            1
            for msg in turn_messages[:last_ai_idx]
            if isinstance(msg, AIMessage) and msg.invalid_tool_calls
        )
        can_retry = prior_invalid_batches < self._max_recoveries_per_turn
        final_attempt = prior_invalid_batches + 1 >= self._max_recoveries_per_turn

        tool_messages: list[ToolMessage] = []
        for inv in unanswered:
            call_id = str(inv["id"])
            name = str(inv.get("name") or "unknown")
            content = self._build_error_content(
                name=name,
                call_id=call_id,
                raw_args=inv.get("args"),
                state=state,
                runtime=runtime,
                messages=messages,
                final_attempt=final_attempt,
            )
            tool_messages.append(
                ToolMessage(
                    tool_call_id=call_id,
                    name=name,
                    status="error",
                    content=content,
                    artifact=None,
                )
            )

        update: dict[str, Any] = {"messages": tool_messages}
        if not ai_message.tool_calls and can_retry:
            update["jump_to"] = "model"
        return update

    @hook_config(can_jump_to=["model"])
    def after_model(self, state: Mapping[str, Any], runtime: Any) -> dict[str, Any] | None:
        return self._recover(state, runtime)

    @hook_config(can_jump_to=["model"])
    async def aafter_model(self, state: Mapping[str, Any], runtime: Any) -> dict[str, Any] | None:
        return self._recover(state, runtime)


__all__ = [
    "DEFAULT_MAX_INVALID_RECOVERIES_PER_TURN",
    "InvalidToolCallRecoveryMiddleware",
]
