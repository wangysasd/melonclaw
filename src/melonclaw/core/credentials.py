"""凭据识别、区间合并与安全替换，供工具、显示和追踪共用。"""
import json
import re
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import urlsplit

from langchain.agents.middleware import PIIMatch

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
    "cookie",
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
    r"(?:secret|password|passwd|authorization|cookie|token|key)"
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
    r"(?i)\b(?P<key>authorization|cookie)\b[\"']?\s*[:=]\s*"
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
    """排序并合并重叠区间，保证替换的区间严格不重叠。"""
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
    pieces = []
    offset = 0
    for match in matches:
        pieces.extend((text[offset:match["start"]], f"[REDACTED_{match['type'].upper()}]"))
        offset = match["end"]
    return "".join((*pieces, text[offset:]))


def redact_json_value(
    value: Any,
    *,
    detector: Callable[[str], list[PIIMatch]] | None = None,
) -> tuple[Any, bool]:
    """结构化递归脱敏 JSON 值，返回 (脱敏结果, 是否发生替换)。"""
    active_detector = _DEFAULT_DETECTOR if detector is None else detector
    return _redact_json_node(value, active_detector, depth=0)


def redact_display_text(text: str) -> str:
    """复用工具出口的字段与边界，展示仍使用现有尖括号占位符。"""
    def replace(match):
        if not is_secret_field_name(match["key"]):
            return match[0]
        left = match.start("secret") - match.start()
        right = match.end("secret") - match.start()
        return match[0][:left] + "<redacted>" + match[0][right:]

    for pattern in (_DOUBLE_QUOTED_SECRET_ASSIGNMENT, _SINGLE_QUOTED_SECRET_ASSIGNMENT,
                    _UNQUOTED_AUTH_HEADER, _UNQUOTED_SECRET_ASSIGNMENT):
        text = pattern.sub(replace, text)
    return redact_secret_text(_KNOWN_TOKEN_PREFIX.sub("<redacted-token>", text))
