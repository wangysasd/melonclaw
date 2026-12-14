"""Web 流式事件使用的文本格式化与敏感信息脱敏工具。"""

from __future__ import annotations

import json
from typing import Any

from melonclaw.core.credentials import redact_display_text
from melonclaw.core.mcp_config import redact_mcp_literals


def sanitize_text(value: str) -> str:
    """隐藏常见环境变量、Token、授权字段、私钥与含密 URL。"""
    return redact_display_text(redact_mcp_literals(value))


def _preview(value: Any, limit: int = 4000) -> str:
    """把工具参数或结果转成有限长度的可读文本。"""

    if isinstance(value, str):
        text = value
    else:
        text = json.dumps(value, ensure_ascii=False, default=str)
    text = sanitize_text(text)
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n...（已截断，原始长度 {len(text)}）"


def _decode_tool_args(value: Any) -> Any:
    """将流式工具调用中逐片累积的 JSON 参数尽量还原成对象。"""

    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value
