"""工具结果入模、落库（Checkpoint）与 v3 工具事件流前的凭据脱敏。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping
from functools import partial
from typing import Any, ClassVar

from langchain.agents.middleware import AgentMiddleware, PIIMatch
from langchain.agents.middleware.types import ModelRequest, ModelResponse, ToolCallRequest
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langgraph.stream import ProtocolEvent, StreamTransformer
from langgraph.types import Command

from melonclaw.core.config import Settings
from melonclaw.core.credentials import (
    _REDACTED_SECRET,
    build_tool_result_secret_detector,
    is_placeholder_value,
    is_secret_field_name,
    known_runtime_secrets,
    redact_json_value,
    redact_secret_text,
)


def _redact_content(
    content: str | list[str | dict[str, Any]],
    redact_fn: Callable[[str], str],
) -> tuple[str | list[str | dict[str, Any]], bool]:
    """保留 ToolMessage.content 形状，脱敏字符串或文本块。"""
    if isinstance(content, str):
        redacted = redact_fn(content)
        return (redacted, True) if redacted != content else (content, False)
    if not isinstance(content, list):
        return content, False
    new_blocks: list[str | dict[str, Any]] = []
    changed = False
    for block in content:
        if isinstance(block, str):
            redacted = redact_fn(block)
            changed = changed or (redacted != block)
            new_blocks.append(redacted)
        elif isinstance(block, dict):
            text = block.get("text")
            if isinstance(text, str):
                redacted = redact_fn(text)
                if redacted != text:
                    changed = True
                    new_blocks.append({**block, "text": redacted})
                    continue
            new_blocks.append(block)
        else:
            new_blocks.append(block)
    return (new_blocks, True) if changed else (content, False)


def _redact_tool_message(
    message: ToolMessage,
    redact_fn: Callable[[str], str],
    detector: Callable[[str], list[PIIMatch]] | None = None,
) -> ToolMessage:
    updates: dict[str, Any] = {}
    if message.content:
        new_content, changed = _redact_content(message.content, redact_fn)
        if changed:
            updates["content"] = new_content
    if message.artifact is not None:
        new_artifact, artifact_changed = redact_json_value(message.artifact, detector=detector)
        if artifact_changed:
            updates["artifact"] = new_artifact
    return message.model_copy(update=updates) if updates else message


def _redact_tool_result(
    result: ToolMessage | Command[Any],
    redact_fn: Callable[[str], str],
    detector: Callable[[str], list[PIIMatch]] | None = None,
) -> ToolMessage | Command[Any]:
    if isinstance(result, ToolMessage):
        return _redact_tool_message(result, redact_fn, detector)
    if isinstance(result, Command) and isinstance(result.update, Mapping):
        messages = result.update.get("messages")
        if isinstance(messages, list):
            changed = False
            next_messages = []
            for item in messages:
                if isinstance(item, ToolMessage):
                    redacted = _redact_tool_message(item, redact_fn, detector)
                    changed = changed or (redacted is not item)
                    next_messages.append(redacted)
                else:
                    next_messages.append(item)
            if changed:
                return Command(
                    graph=result.graph,
                    update={**result.update, "messages": next_messages},
                    resume=result.resume,
                    goto=result.goto,
                )
    return result


def _redact_wire_value(
    value: Any,
    redact_fn: Callable[[str], str],
    *,
    detector: Callable[[str], list[PIIMatch]] | None = None,
    depth: int = 0,
) -> Any:
    """递归脱敏 v3 tools 通道载荷，绝不接触 messages 通道的 AI 流式正文。"""
    if depth > 24:
        return value
    if isinstance(value, str):
        return redact_fn(value)
    if isinstance(value, ToolMessage):
        return _redact_tool_message(value, redact_fn, detector)
    if isinstance(value, Command):
        if value.update is None:
            return value
        return Command(
            graph=value.graph,
            update=_redact_wire_value(value.update, redact_fn, detector=detector, depth=depth + 1),
            resume=value.resume,
            goto=value.goto,
        )
    if isinstance(value, BaseMessage):
        if not value.content:
            return value
        new_content, changed = _redact_content(value.content, redact_fn)
        return value.model_copy(update={"content": new_content}) if changed else value
    if isinstance(value, dict):
        return {
            key: (
                _REDACTED_SECRET
                if isinstance(key, str)
                and is_secret_field_name(key)
                and isinstance(item, str)
                and not is_placeholder_value(item)
                else _redact_wire_value(item, redact_fn, detector=detector, depth=depth + 1)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_wire_value(item, redact_fn, detector=detector, depth=depth + 1) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_wire_value(item, redact_fn, detector=detector, depth=depth + 1) for item in value)
    return value


class _ToolResultStreamTransformer(StreamTransformer):
    """仅脱敏 v3 `tools` 通道事件，不对 `messages` 通道正文/推理增量做任何缓冲。"""

    before_builtins: ClassVar[bool] = True
    required_stream_modes: ClassVar[tuple[str, ...]] = ("tools",)

    def __init__(
        self,
        scope: tuple[str, ...] = (),
        *,
        redact_fn: Callable[[str], str],
        detector: Callable[[str], list[PIIMatch]] | None = None,
    ) -> None:
        super().__init__(scope)
        self._redact_fn = redact_fn
        self._detector = detector

    def init(self) -> dict[str, Any]:
        return {}

    def process(self, event: ProtocolEvent) -> bool:
        if event["method"] != "tools":
            return True
        data = event["params"].get("data")
        if not isinstance(data, dict):
            return True
        kind = data.get("event")
        if kind == "tool-started" and "input" in data:
            data["input"] = _redact_wire_value(data["input"], self._redact_fn, detector=self._detector)
        elif kind == "tool-finished" and "output" in data:
            data["output"] = _redact_wire_value(data["output"], self._redact_fn, detector=self._detector)
        elif kind == "tool-output-delta" and isinstance(data.get("delta"), str):
            data["delta"] = self._redact_fn(data["delta"])
        elif kind == "tool-error" and isinstance(data.get("message"), str):
            data["message"] = self._redact_fn(data["message"])
        return True

    def finalize(self) -> None:
        return None

    def fail(self, err: BaseException) -> None:  # noqa: ARG002
        return None


class ToolResultRedactionMiddleware(AgentMiddleware):
    """在模型结果与工具返回提交到 Checkpoint 之前、以及 v3 工具事件发出前脱敏凭据。"""

    def __init__(self, known_secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._detector = build_tool_result_secret_detector(known_secrets)
        self._redact_fn: Callable[[str], str] = partial(
            redact_secret_text, detector=self._detector
        )
        self.transformers = (
            partial(_ToolResultStreamTransformer, redact_fn=self._redact_fn, detector=self._detector),
        )

    def wrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], ModelResponse[Any]],
    ) -> ModelResponse[Any] | AIMessage:
        from melonclaw.core.genui_guard import sanitize_model_response

        return sanitize_model_response(handler(request), self._detector)

    async def awrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], Awaitable[ModelResponse[Any]]],
    ) -> ModelResponse[Any] | AIMessage:
        from melonclaw.core.genui_guard import sanitize_model_response

        return sanitize_model_response(await handler(request), self._detector)

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        return _redact_tool_result(handler(request), self._redact_fn, self._detector)

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        return _redact_tool_result(await handler(request), self._redact_fn, self._detector)


def build_tool_result_pii_middleware(settings: Settings) -> ToolResultRedactionMiddleware:
    """构造覆盖 Checkpoint、出站模型入参及 v3 工具事件流的凭据脱敏中间件。"""
    return ToolResultRedactionMiddleware(known_runtime_secrets(settings))


__all__ = [
    "ToolResultRedactionMiddleware",
    "build_tool_result_pii_middleware",
    "build_tool_result_secret_detector",
    "is_placeholder_value",
    "is_secret_field_name",
    "known_runtime_secrets",
    "redact_json_value",
    "redact_secret_text",
]
