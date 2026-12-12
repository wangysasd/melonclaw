"""GenUI 入库前（Pre-Checkpoint）凭据清洗与体积守卫。"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

from langchain.agents.middleware import PIIMatch
from langchain.agents.middleware.types import ModelResponse
from langchain_core.messages import AIMessage

from melonclaw.core.genui_budget import (
    GENUI_REJECTED_MARKER,
    GENUI_TOOL_NAMES,
)
from melonclaw.core.genui_directives import (
    MAX_ARGS_BYTES,
    MAX_CONTAINER_DEPTH,
    GenUIValidationError,
    validate_bounded_json,
)
from melonclaw.core.tool_redaction import (
    build_tool_result_secret_detector,
    is_placeholder_value,
    is_secret_field_name,
    redact_secret_text,
)

_DEFAULT_DETECTOR = build_tool_result_secret_detector()
_ALLOWED_REJECTED_CODES = frozenset({"GENUI_REDACTED_INPUT", "GENUI_PAYLOAD_TOO_LARGE", "GENUI_INVALID_JSON"})
_SAFE_REJECTED_JSON_STRINGS = frozenset(
    json.dumps({GENUI_REJECTED_MARKER: code}, ensure_ascii=False) for code in _ALLOWED_REJECTED_CODES
)


def _is_already_rejected_marker(payload: Any) -> bool:
    return (
        isinstance(payload, Mapping)
        and len(payload) == 1
        and isinstance(payload.get(GENUI_REJECTED_MARKER), str)
        and payload[GENUI_REJECTED_MARKER] in _ALLOWED_REJECTED_CODES
    )


def _has_any_genui_reference(message: AIMessage) -> bool:
    for tc in message.tool_calls or ():
        if isinstance(tc, Mapping) and tc.get("name") in GENUI_TOOL_NAMES:
            return True
    for inv in message.invalid_tool_calls or ():
        if isinstance(inv, Mapping) and inv.get("name") in GENUI_TOOL_NAMES:
            return True
    if isinstance(message.additional_kwargs, Mapping) and message.additional_kwargs:
        raw_calls = message.additional_kwargs.get("tool_calls")
        if isinstance(raw_calls, list):
            for entry in raw_calls:
                if isinstance(entry, Mapping):
                    fn = entry.get("function")
                    name = fn.get("name") if isinstance(fn, Mapping) else entry.get("name")
                    if isinstance(name, str) and name in GENUI_TOOL_NAMES:
                        return True
        fn_call = message.additional_kwargs.get("function_call")
        if isinstance(fn_call, Mapping) and isinstance(fn_call.get("name"), str) and fn_call["name"] in GENUI_TOOL_NAMES:
            return True
    if isinstance(message.content, list):
        for block in message.content:
            if (
                isinstance(block, Mapping)
                and block.get("type") in ("tool_use", "tool_call", "server_tool_use")
                and isinstance(block.get("name"), str) and block["name"] in GENUI_TOOL_NAMES
            ):
                return True
    return False


def contains_secret_or_unsafe_genui_args(
    args: Any,
    *,
    detector: Callable[[str], list[PIIMatch]] | None = None,
    max_bytes: int = MAX_ARGS_BYTES,
    max_depth: int = MAX_CONTAINER_DEPTH,
) -> tuple[bool, str | None]:
    """有界检查 GenUI 工具参数是否含凭据、敏感字段、超限体积或无法安全清理的结构。"""

    active_detector = _DEFAULT_DETECTOR if detector is None else detector

    def _check_string(text: str, path: str) -> None:
        if active_detector(text):
            raise GenUIValidationError("GENUI_REDACTED_INPUT", "包含受保护凭据", [(path, "凭据")])
        stripped = text.lstrip()
        if stripped.startswith(("{", "[")):
            if redact_secret_text(text, detector=active_detector) != text:
                raise GenUIValidationError("GENUI_REDACTED_INPUT", "包含受保护凭据", [(path, "凭据")])

    def _check_key(key: str, item: Any, path: str) -> None:
        if not is_secret_field_name(key):
            return
        # 仅当敏感键名对应非占位字符串时才拒绝；布尔/空值/有限数字等无害值不误杀。
        if isinstance(item, str) and not is_placeholder_value(item):
            raise GenUIValidationError("GENUI_REDACTED_INPUT", "包含疑似凭据字段值", [(path, "凭据")])

    try:
        validate_bounded_json(
            args,
            max_bytes=max_bytes,
            max_depth=max_depth,
            allow_tuple=True,
            check_string=_check_string,
            check_key=_check_key,
        )
    except GenUIValidationError as exc:
        if exc.code == "GENUI_PAYLOAD_TOO_LARGE":
            return True, "GENUI_PAYLOAD_TOO_LARGE"
        return True, "GENUI_REDACTED_INPUT"
    except (TypeError, ValueError, RecursionError):
        return True, "GENUI_REDACTED_INPUT"
    return False, None


def _sanitize_genui_provider_copies(
    message: AIMessage,
    rejected_by_id: dict[str, str],
    rejected_names: set[str],
    detector: Callable[[str], list[PIIMatch]],
) -> dict[str, Any]:
    """同步清理 additional_kwargs 与标准/供应商内容块中的 GenUI 调用副本。"""

    def clean_copy(entry: dict[str, Any], *, legacy: bool = False) -> dict[str, Any]:
        fn = entry.get("function")
        containers = [entry, fn] if isinstance(fn, dict) else [entry]
        call_id = str(entry.get("id") or "")
        reason = rejected_by_id.get(call_id)
        names = [obj["name"] for obj in containers if isinstance(obj.get("name"), str)]
        if not reason and not any(name in GENUI_TOOL_NAMES for name in names):
            return entry
        if (legacy or not call_id) and any(name in rejected_names for name in names):
            reason = reason or "GENUI_REDACTED_INPUT"

        # 供应商可能同时保留结构化参数、原始 JSON 与解析错误。逐份检查。
        keys = ("input", "args", "arguments", "error")
        for obj in containers:
            for key in keys:
                if key not in obj or reason:
                    continue
                raw = obj[key]
                if key != "error" and _is_already_rejected_marker(raw):
                    continue
                if isinstance(raw, str):
                    if key != "error" and raw in _SAFE_REJECTED_JSON_STRINGS:
                        continue
                    if len(raw.encode("utf-8", errors="replace")) > MAX_ARGS_BYTES:
                        reason = "GENUI_PAYLOAD_TOO_LARGE"
                        continue
                    if GENUI_REJECTED_MARKER in raw or redact_secret_text(raw, detector=detector) != raw:
                        reason = "GENUI_REDACTED_INPUT"
                        continue
                    if key == "arguments":
                        try:
                            raw = json.loads(raw)
                        except (ValueError, RecursionError):
                            reason = "GENUI_INVALID_JSON"
                            continue
                unsafe, detected = contains_secret_or_unsafe_genui_args(raw, detector=detector)
                if unsafe:
                    reason = detected or "GENUI_REDACTED_INPUT"
        if not reason:
            return entry
        marker = {GENUI_REJECTED_MARKER: reason}
        patched = dict(entry)
        targets = [patched]
        if isinstance(fn, dict):
            patched["function"] = dict(fn)
            targets.append(patched["function"])
        for target in targets:
            for key in keys:
                if key in target:
                    target[key] = reason if key == "error" else (
                        json.dumps(marker) if key == "arguments" else marker
                    )
        return patched

    updates: dict[str, Any] = {}
    kwargs = dict(message.additional_kwargs or {})
    calls = kwargs.get("tool_calls")
    if isinstance(calls, list):
        kwargs["tool_calls"] = [clean_copy(c) if isinstance(c, dict) else c for c in calls]
    legacy = kwargs.get("function_call")
    if isinstance(legacy, dict):
        kwargs["function_call"] = clean_copy(legacy, legacy=True)
    if kwargs != message.additional_kwargs:
        updates["additional_kwargs"] = kwargs
    if isinstance(message.content, list):
        blocks = [
            clean_copy(block) if isinstance(block, dict) and block.get("type") in (
                "tool_use", "tool_call", "server_tool_use"
            ) else block
            for block in message.content
        ]
        if blocks != message.content:
            updates["content"] = blocks

    return updates


def sanitize_genui_ai_message(
    message: AIMessage,
    detector: Callable[[str], list[PIIMatch]] | None = None,
) -> AIMessage:
    """在 Checkpoint 写入前清洗 AIMessage 中含凭据/超限/不安全的 GenUI 工具调用副本。"""

    if not _has_any_genui_reference(message):
        return message

    active_detector = _DEFAULT_DETECTOR if detector is None else detector
    rejected_by_id: dict[str, str] = {}
    rejected_names: set[str] = set()
    updates: dict[str, Any] = {}

    if message.tool_calls:
        new_tool_calls = []
        tc_changed = False
        for tc in message.tool_calls:
            if not isinstance(tc, Mapping) or tc.get("name") not in GENUI_TOOL_NAMES:
                new_tool_calls.append(tc)
                continue
            args = tc.get("args")
            if _is_already_rejected_marker(args):
                tc_id = str(tc.get("id") or "")
                if tc_id:
                    rejected_by_id[tc_id] = str(args[GENUI_REJECTED_MARKER] or "GENUI_REDACTED_INPUT")
                rejected_names.add(str(tc["name"]))
                new_tool_calls.append(tc)
                continue
            unsafe, reason = contains_secret_or_unsafe_genui_args(args, detector=active_detector)
            if unsafe:
                code = reason or "GENUI_REDACTED_INPUT"
                tc_id = str(tc.get("id") or "")
                if tc_id:
                    rejected_by_id[tc_id] = code
                rejected_names.add(str(tc["name"]))
                new_tool_calls.append({**tc, "args": {GENUI_REJECTED_MARKER: code}})
                tc_changed = True
            else:
                new_tool_calls.append(tc)
        if tc_changed:
            updates["tool_calls"] = new_tool_calls

    if message.invalid_tool_calls:
        new_invalid = []
        inv_changed = False
        for inv in message.invalid_tool_calls:
            if not isinstance(inv, Mapping) or inv.get("name") not in GENUI_TOOL_NAMES:
                new_invalid.append(inv)
                continue
            raw_args = inv.get("args")
            raw_err = inv.get("error")
            args_str = raw_args if isinstance(raw_args, str) else ""
            too_large = len(args_str.encode("utf-8", errors="replace")) > MAX_ARGS_BYTES
            has_marker = GENUI_REJECTED_MARKER in args_str
            has_secret = bool(args_str and redact_secret_text(args_str, detector=active_detector) != args_str)
            err_secret = bool(isinstance(raw_err, str) and redact_secret_text(raw_err, detector=active_detector) != raw_err)
            if too_large or has_marker or has_secret or err_secret:
                code = "GENUI_PAYLOAD_TOO_LARGE" if too_large else "GENUI_REDACTED_INPUT"
                inv_id = str(inv.get("id") or "")
                if inv_id:
                    rejected_by_id[inv_id] = code
                rejected_names.add(str(inv["name"]))
                new_invalid.append(
                    {
                        **inv,
                        "args": json.dumps({GENUI_REJECTED_MARKER: code}, ensure_ascii=False),
                        "error": f"{code}: 参数未通过安全校验",
                    }
                )
                inv_changed = True
            else:
                new_invalid.append(inv)
        if inv_changed:
            updates["invalid_tool_calls"] = new_invalid

    if rejected_by_id or rejected_names or message.additional_kwargs or isinstance(message.content, list):
        updates.update(
            _sanitize_genui_provider_copies(message, rejected_by_id, rejected_names, active_detector)
        )

    return message.model_copy(update=updates) if updates else message


def sanitize_model_response(
    response: ModelResponse[Any] | AIMessage,
    detector: Callable[[str], list[PIIMatch]],
) -> ModelResponse[Any] | AIMessage:
    if isinstance(response, AIMessage):
        return sanitize_genui_ai_message(response, detector)
    if isinstance(response, ModelResponse):
        changed = False
        sanitized_result = []
        for item in response.result:
            if isinstance(item, AIMessage):
                cleaned = sanitize_genui_ai_message(item, detector)
                changed = changed or (cleaned is not item)
                sanitized_result.append(cleaned)
            else:
                sanitized_result.append(item)
        if changed:
            return ModelResponse(
                result=sanitized_result,
                structured_response=response.structured_response,
            )
    return response


__all__ = [
    "contains_secret_or_unsafe_genui_args",
    "sanitize_genui_ai_message",
    "sanitize_model_response",
]
