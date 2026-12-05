"""请求级本轮知识库补充说明中间件；只修改本次调用的消息副本，不落入 Checkpoint。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from langchain.agents.middleware.types import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import HumanMessage

from melonclaw.core.prompts import KNOWLEDGE_GUIDANCE

TURN_NOTE_KWARG = "_turn_note"


def is_turn_note(message: Any) -> bool:
    """判断消息是否为本中间件注入的瞬态 turn-note。"""

    if isinstance(message, Mapping):
        kwargs = message.get("additional_kwargs")
        return bool(isinstance(kwargs, Mapping) and kwargs.get(TURN_NOTE_KWARG))
    kwargs = getattr(message, "additional_kwargs", None)
    return bool(isinstance(kwargs, Mapping) and kwargs.get(TURN_NOTE_KWARG))


def _message_id(message: Any) -> str | None:
    value = message.get("id") if isinstance(message, Mapping) else getattr(message, "id", None)
    return str(value) if value else None


def _is_user_message(message: Any) -> bool:
    if is_turn_note(message):
        return False
    if isinstance(message, Mapping):
        role = str(message.get("role") or message.get("type") or "")
        return role in {"human", "user"}
    return str(getattr(message, "type", "") or "") in {"human", "user"}


def _target_user_index(messages: list[Any], user_message_id: str) -> int | None:
    if user_message_id:
        for index in range(len(messages) - 1, -1, -1):
            if _is_user_message(messages[index]) and _message_id(messages[index]) == user_message_id:
                return index
    for index in range(len(messages) - 1, -1, -1):
        if _is_user_message(messages[index]):
            return index
    return None


class KnowledgeTurnNoteMiddleware(AgentMiddleware):
    """在最新用户消息之后临时插入本轮知识库选择说明，不写入图状态。"""

    def _inject(self, request: ModelRequest) -> ModelRequest:
        runtime = getattr(request, "runtime", None)
        context = getattr(runtime, "context", None)
        note_text = str(getattr(context, "knowledge_turn_note", "") or "").strip()
        has_selected = bool(getattr(context, "knowledge_base_ids", ()))
        parts = [part for part in (note_text, KNOWLEDGE_GUIDANCE if has_selected else "") if part]
        if not parts:
            return request
        combined = "\n\n".join(parts)
        messages = list(request.messages)
        if any(is_turn_note(message) for message in messages):
            return request
        user_message_id = str(getattr(context, "user_message_id", "") or "")
        target_index = _target_user_index(messages, user_message_id)
        if target_index is None:
            return request
        note = HumanMessage(
            content=f"[本轮运行时附注，仅供内部判断，勿向用户复述]\n{combined}",
            additional_kwargs={TURN_NOTE_KWARG: True},
        )
        messages.insert(target_index + 1, note)
        return request.override(messages=messages)

    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelResponse:
        return handler(self._inject(request))

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        return await handler(self._inject(request))
