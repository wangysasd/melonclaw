"""工具结果入模、落库（Checkpoint）与 v3 工具事件流前的凭据脱敏。"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from functools import partial
from typing import Any, ClassVar
from urllib.parse import urlsplit

from langchain.agents.middleware import AgentMiddleware, PIIMatch
from langchain.agents.middleware._redaction import apply_strategy
from langchain.agents.middleware.types import ModelRequest, ModelResponse, ToolCallRequest
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langgraph.stream import ProtocolEvent, StreamTransformer
from langgraph.types import Command

from melonclaw.core.config import Settings

_MIN_KNOWN_SECRET_LEN = 8
_REDACTED_SECRET = "[REDACTED_SECRET]"

_PEM_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----[\s\S]{1,16384}?-----END [A-Z0-9 ]{0,40}PRIVATE KEY-----"
)
# scheme://user:password@host -> 仅遮盖 user:password 凭据段，保留协议与主机便于排查。
_CREDENTIAL_URL = re.compile(
    r"\b[a-zA-Z][a-zA-Z0-9+.-]{0,15}://(?P<secret>[^\s/\"'@]+:[^\s/\"'@]+)@[^\s\"']+"
)
# URL 查询或路径段中的 token/api_key/secret 参数值。
_URL_SECRET_PARAM = re.compile(
    r"(?i)[?&/](?:token|api[_-]?key|access[_-]?token|secret)=(?P<secret>[^&\s'\"<>#]+)"
)
# Authorization / Bearer / Basic 认证凭据值。
_AUTH_SCHEME_TOKEN = re.compile(
    r"(?i)\b(?:bearer|basic)\s+(?P<secret>[A-Za-z0-9._~+/=-]{8,})"
)
# 高置信度云服务与模型供应商凭据前缀（避免误伤常规金融编码与普通文本）。
_KNOWN_TOKEN_PREFIX = re.compile(
    r"\b(?:"
    r"(?:sk|pk|tvly|ghp|gho|ghu|ghs|ghr|glpat|xoxb|xoxp|xoxa|xoxr)-[A-Za-z0-9_-]{8,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|LTAI[A-Za-z0-9]{12,}"
    r")\b"
)

# 凭据字段名判定：显式排除长度/计数/名称/开关/时间/策略等非凭据元字段。
_SECRET_CORE_TOKENS = frozenset({
    "secret",
    "password",
    "passwd",
    "authorization",
    "apikey",
    "accesstoken",
    "refreshtoken",
    "authtoken",
    "mcptoken",
    "privatekey",
})
_SECRET_TWO_WORD_PAIRS = frozenset({
    ("api", "key"),
    ("access", "token"),
    ("refresh", "token"),
    ("auth", "token"),
    ("mcp", "token"),
    ("private", "key"),
    ("client", "secret"),
    ("signing", "secret"),
    ("jwt", "secret"),
    ("hmac", "key"),
    ("access", "secret"),
    ("key", "secret"),
})
_NON_SECRET_SUFFIXES = frozenset({
    "length",
    "len",
    "min",
    "max",
    "count",
    "size",
    "limit",
    "name",
    "names",
    "field",
    "fields",
    "type",
    "kind",
    "mode",
    "status",
    "state",
    "enabled",
    "disabled",
    "required",
    "optional",
    "exists",
    "present",
    "set",
    "configured",
    "expired",
    "expires",
    "expiry",
    "ttl",
    "age",
    "at",
    "time",
    "date",
    "policy",
    "rule",
    "rules",
    "hint",
    "prompt",
    "label",
    "title",
    "desc",
    "description",
    "id",
    "ids",
    "format",
    "pattern",
    "version",
    "alg",
    "algorithm",
    "bits",
    "bytes",
    "chars",
    "preview",
    "masked",
    "hash",
    "digest",
    "env",
    "var",
    "variable",
})
_NON_SECRET_PREFIXES = frozenset({
    "has",
    "is",
    "allow",
    "require",
    "enable",
    "disable",
    "min",
    "max",
    "num",
    "total",
})
_KEY_SPLIT = re.compile(r"[_-]+|(?<=[a-z0-9])(?=[A-Z])")

# 仅匹配含凭据词根的键名，再由 is_secret_field_name 精细过滤；
# 引号分支中反斜杠转义 \\. 与普通字符类 [^"\\\r\n] 严格互斥，杜绝回溯爆炸（ReDoS）。
_CANDIDATE_SECRET_KEY = (
    r"[A-Za-z0-9_-]{0,60}"
    r"(?:secret|password|passwd|authorization|token|key)"
    r"[A-Za-z0-9_-]{0,20}"
)
_DOUBLE_QUOTED_SECRET_ASSIGNMENT = re.compile(
    rf"(?i)\b(?P<key>{_CANDIDATE_SECRET_KEY})\b[\"']?\s*[:=]\s*"
    r"\"(?P<secret>(?:\\.|[^\"\\\r\n])+)\""
)
_SINGLE_QUOTED_SECRET_ASSIGNMENT = re.compile(
    rf"(?i)\b(?P<key>{_CANDIDATE_SECRET_KEY})\b[\"']?\s*[:=]\s*"
    r"'(?P<secret>(?:\\.|[^'\\\r\n])+)'"
)
_UNQUOTED_SECRET_ASSIGNMENT = re.compile(
    rf"(?i)\b(?P<key>{_CANDIDATE_SECRET_KEY})\b[\"']?\s*[:=]\s*"
    r"(?P<secret>[^\"'\s,;}\]\r\n&#]+)"
)
_UNQUOTED_AUTH_HEADER = re.compile(
    r"(?i)\b(?P<key>authorization)\b[\"']?\s*[:=]\s*"
    r"(?P<secret>[^\"'\s\r\n][^\r\n,;}\]]*)"
)

_ENV_PLACEHOLDER = re.compile(r"^\$\{[A-Za-z_][A-Za-z0-9_]*\}$")
_SMALL_INTEGER = re.compile(r"^-?\d{1,5}$")
_IGNORED_LITERALS = frozenset({"true", "false", "null", "none", "undefined", "redacted"})


def is_secret_field_name(key: str) -> bool:
    """判断字段名是否指向真实凭据值，而非长度、数量、开关、时间等元信息。"""
    parts = [part.lower() for part in _KEY_SPLIT.split(key.strip()) if part]
    if not parts:
        return False
    if parts[0] in _NON_SECRET_PREFIXES:
        return False
    if parts[-1] in _NON_SECRET_SUFFIXES:
        return False
    if parts[-1] in _SECRET_CORE_TOKENS or parts == ["token"]:
        return True
    if len(parts) >= 2 and (parts[-2], parts[-1]) in _SECRET_TWO_WORD_PAIRS:
        return True
    if parts[-1] == "token" and len(parts) >= 2:
        return True
    return False


def is_placeholder_value(value: str) -> bool:
    """跳过已脱敏占位符、掩码预览（如 ****）、环境变量引用与布尔空值。"""
    stripped = value.strip()
    if not stripped:
        return True
    lower = stripped.lower()
    if lower in _IGNORED_LITERALS:
        return True
    if "****" in stripped or "<redacted" in lower or "[redacted" in lower:
        return True
    if _ENV_PLACEHOLDER.fullmatch(stripped):
        return True
    return False


def _merge_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """排序并合并重叠区间，保证传给 apply_strategy 的区间严格不重叠。"""
    if not spans:
        return []
    ordered = sorted(spans)
    merged: list[tuple[int, int]] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def known_runtime_secrets(settings: Settings) -> tuple[str, ...]:
    """提取应用自身配置的敏感凭据字面值，防止经工具输出外泄到外部 LLM 或前端。"""
    candidates: list[str] = [
        settings.jwt_secret,
        settings.deepseek_api_key,
        settings.knowledge_embedding_api_key,
        settings.langfuse_secret_key,
        settings.sms_access_key_secret,
        settings.phone_hmac_key,
    ]
    if settings.database_url:
        parsed = urlsplit(settings.database_url)
        if parsed.password:
            candidates.append(parsed.password)
        if parsed.username and parsed.password:
            candidates.append(f"{parsed.username}:{parsed.password}")
    deduped: list[str] = []
    seen: set[str] = set()
    for raw in candidates:
        value = raw.strip()
        if len(value) < _MIN_KNOWN_SECRET_LEN or value in seen:
            continue
        seen.add(value)
        deduped.append(value)
    return tuple(deduped)


def build_tool_result_secret_detector(
    known_secrets: Iterable[str] = (),
) -> Callable[[str], list[PIIMatch]]:
    """构造凭据检测器，只匹配真实秘密值区间。"""
    literal_secrets = tuple(
        secret
        for secret in dict.fromkeys(s.strip() for s in known_secrets)
        if len(secret) >= _MIN_KNOWN_SECRET_LEN
    )

    def detect(content: str) -> list[PIIMatch]:
        if not content:
            return []
        spans: list[tuple[int, int]] = []

        for secret in literal_secrets:
            offset = 0
            while True:
                idx = content.find(secret, offset)
                if idx < 0:
                    break
                spans.append((idx, idx + len(secret)))
                offset = idx + len(secret)

        if (
            "PRIVATE KEY-----" in content
            and "-----BEGIN " in content
            and "-----END " in content
        ):
            for match in _PEM_PRIVATE_KEY.finditer(content):
                spans.append((match.start(), match.end()))

        if "://" in content and "@" in content:
            for match in _CREDENTIAL_URL.finditer(content):
                value = match.group("secret")
                if not is_placeholder_value(value):
                    spans.append((match.start("secret"), match.end("secret")))

        for pattern in (_URL_SECRET_PARAM, _AUTH_SCHEME_TOKEN):
            for match in pattern.finditer(content):
                value = match.group("secret")
                if not is_placeholder_value(value):
                    spans.append((match.start("secret"), match.end("secret")))

        for match in _KNOWN_TOKEN_PREFIX.finditer(content):
            value = match.group(0)
            if not is_placeholder_value(value):
                spans.append((match.start(), match.end()))

        for pattern in (
            _DOUBLE_QUOTED_SECRET_ASSIGNMENT,
            _SINGLE_QUOTED_SECRET_ASSIGNMENT,
        ):
            for match in pattern.finditer(content):
                if not is_secret_field_name(match.group("key")):
                    continue
                value = match.group("secret")
                if not is_placeholder_value(value):
                    spans.append((match.start("secret"), match.end("secret")))

        for pattern in (_UNQUOTED_AUTH_HEADER, _UNQUOTED_SECRET_ASSIGNMENT):
            for match in pattern.finditer(content):
                if not is_secret_field_name(match.group("key")):
                    continue
                value = match.group("secret")
                if (
                    is_placeholder_value(value)
                    or _SMALL_INTEGER.fullmatch(value)
                    or value.startswith(("{", "[", "}", "]"))
                ):
                    continue
                spans.append((match.start("secret"), match.end("secret")))

        merged = _merge_spans(spans)
        return [
            {
                "type": "secret",
                "value": content[start:end],
                "start": start,
                "end": end,
            }
            for start, end in merged
        ]

    return detect


_DEFAULT_DETECTOR = build_tool_result_secret_detector()


def _redact_json_node(
    node: Any,
    detector: Callable[[str], list[PIIMatch]],
    *,
    depth: int = 0,
) -> tuple[Any, bool]:
    """结构化递归脱敏 JSON 节点，保持数值、布尔与嵌套 JSON 语法合法。"""
    if depth > 24:
        return node, False
    if isinstance(node, dict):
        changed = False
        result: dict[Any, Any] = {}
        for key, value in node.items():
            if (
                isinstance(key, str)
                and is_secret_field_name(key)
                and isinstance(value, str)
                and not is_placeholder_value(value)
            ):
                result[key] = _REDACTED_SECRET
                changed = True
                continue
            next_value, item_changed = _redact_json_node(value, detector, depth=depth + 1)
            result[key] = next_value
            changed = changed or item_changed
        return (result, True) if changed else (node, False)
    if isinstance(node, list):
        changed = False
        items = []
        for item in node:
            next_item, item_changed = _redact_json_node(item, detector, depth=depth + 1)
            items.append(next_item)
            changed = changed or item_changed
        return (items, True) if changed else (node, False)
    if isinstance(node, str):
        redacted = redact_secret_text(node, detector=detector, _depth=depth + 1)
        return (redacted, True) if redacted != node else (node, False)
    return node, False


def redact_secret_text(
    text: str,
    *,
    detector: Callable[[str], list[PIIMatch]] | None = None,
    _depth: int = 0,
) -> str:
    """对单段文本或 JSON 字符串做凭据脱敏；无命中时原样返回。"""
    if not text:
        return text
    active_detector = _DEFAULT_DETECTOR if detector is None else detector
    stripped = text.lstrip()
    if _depth <= 12 and stripped.startswith(("{", "[")):
        try:
            decoded = json.loads(text)
        except (ValueError, RecursionError):
            decoded = None
        if isinstance(decoded, (dict, list)):
            redacted_node, changed = _redact_json_node(decoded, active_detector, depth=_depth)
            if changed:
                return json.dumps(redacted_node, ensure_ascii=False)
            return text
    matches = active_detector(text)
    if not matches:
        return text
    return apply_strategy(text, matches, "redact")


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


def redact_json_value(
    value: Any,
    *,
    detector: Callable[[str], list[PIIMatch]] | None = None,
) -> tuple[Any, bool]:
    """结构化递归脱敏 JSON 值，返回 (脱敏结果, 是否发生替换)。"""
    active_detector = _DEFAULT_DETECTOR if detector is None else detector
    return _redact_json_node(value, active_detector, depth=0)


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
