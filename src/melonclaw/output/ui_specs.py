"""GenUI 原始 v3 tools 通道提取、终态兜底文案与纯执行轨迹预算裁剪。"""

from __future__ import annotations

import copy
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, ClassVar

from langchain_core.messages import ToolMessage
from langgraph.stream import ProtocolEvent, StreamTransformer

from melonclaw.core.genui_catalog import (
    GENUI_REJECTED_MARKER,
    GENUI_TOOL_NAMES,
    MAX_ASSISTANT_STEPS_BYTES,
    compact_json_bytes,
    validate_ui_spec_envelope,
)
from melonclaw.core.tool_redaction import redact_secret_text
from melonclaw.output.content import content_to_text
from melonclaw.output.formatting import _decode_tool_args, sanitize_text
from melonclaw.output.knowledge_sources import SOURCE_TOOLS

TRUNCATION_MARKER = "\n…（执行轨迹已截断）"
_PREFLIGHT_PREFIXES = (
    "GENUI_ATTEMPT_LIMIT_EXCEEDED:",
    "GENUI_REDACTED_INPUT:",
    "GENUI_PAYLOAD_TOO_LARGE:",
    "GENUI_INVALID_JSON:",
)


def extract_ui_title_from_args(args: Any) -> str | None:
    """从清洗后的工具参数提取脱敏卡片标题；拒绝标记或无效参数返回 None。"""

    decoded = _decode_tool_args(args)
    if not isinstance(decoded, Mapping):
        return None
    if GENUI_REJECTED_MARKER in decoded:
        return None
    raw_title = decoded.get("title")
    if not isinstance(raw_title, str):
        return None
    cleaned = sanitize_text(redact_secret_text(raw_title)).strip()
    if not cleaned:
        return None
    return cleaned[:120]


@dataclass
class GenUIStreamRecord:
    """单次根命名空间 GenUI 工具调用在原始 v3 tools 通道上的观测结果。"""

    call_id: str
    tool_name: str
    ui_title: str | None = None
    raw_status: str | None = None  # "success" | "error" | "tool_error" | "projection_error"
    ui_spec: dict[str, Any] | None = None
    error_summary: str | None = None
    projection_error_code: str | None = None


class GenUIArtifactCollector:
    """单次流内按 call_id 保存已观测的 GenUI 工具状态与 artifact，不静默淘汰已接纳配置。"""

    def __init__(
        self,
        *,
        authorized_tools: frozenset[str] = GENUI_TOOL_NAMES,
        preflight_queue: Any | None = None,
    ) -> None:
        self.authorized_tools = authorized_tools
        self._preflight_queue = preflight_queue
        self._records: dict[str, GenUIStreamRecord] = {}
        self.raw_results: set[str] = set()

    def record_tool_updates(self, update: Mapping[str, Any]) -> None:
        """Middleware 可在工具运行前或解析失败时直接返回错误 ToolMessage。"""
        for node_update in update.values():
            if not isinstance(node_update, Mapping):
                continue
            messages = node_update.get("messages")
            if not isinstance(messages, (list, tuple)):
                continue
            for message in messages:
                if (
                    isinstance(message, ToolMessage)
                    and message.name in self.authorized_tools
                    and message.status == "error"
                    and message.tool_call_id
                ):
                    content = content_to_text(message.content)
                    if content.startswith(_PREFLIGHT_PREFIXES):
                        summary = _safe_error_summary(content)
                        call_id = str(message.tool_call_id)
                        if self._preflight_queue is not None:
                            self._preflight_queue.put_nowait((call_id, summary))

    def record_started(self, call_id: str, tool_name: str, tool_input: Any) -> None:
        if not call_id or tool_name not in self.authorized_tools:
            return
        title = extract_ui_title_from_args(tool_input)
        existing = self._records.get(call_id)
        if existing is None:
            self._records[call_id] = GenUIStreamRecord(
                call_id=call_id,
                tool_name=tool_name,
                ui_title=title,
            )
        elif title and not existing.ui_title:
            existing.ui_title = title

    def record_finished(self, call_id: str, output: Any) -> None:
        record = self._records.get(call_id)
        if record is None:
            return
        self.raw_results.add(call_id)
        status, content_text, artifact = _extract_tool_message_parts(output)
        if status == "error":
            record.raw_status = "error"
            record.ui_spec = None
            record.error_summary = _safe_error_summary(content_text) or "工具校验未通过，已拒绝。"
            return
        validated = validate_ui_spec_envelope(artifact)
        if validated is None:
            record.raw_status = "projection_error"
            record.ui_spec = None
            record.projection_error_code = "GENUI_PROJECTION_MISSING_SPEC"
            record.error_summary = "GENUI_PROJECTION_MISSING_SPEC: 可视化界面配置投影失败，未生成可保存卡片。"
            return
        record.raw_status = "success"
        record.ui_spec = copy.deepcopy(validated)
        record.ui_title = str(validated.get("title") or record.ui_title or "")[:120] or None
        record.error_summary = None
        record.projection_error_code = None

    def record_error(self, call_id: str, message: Any) -> None:
        record = self._records.get(call_id)
        if record is None:
            return
        self.raw_results.add(call_id)
        record.raw_status = "tool_error"
        record.ui_spec = None
        record.error_summary = _safe_error_summary(message) or "工具执行失败。"

    def ui_title(self, call_id: str) -> str | None:
        record = self._records.get(call_id)
        return record.ui_title if record is not None else None

    def pop(self, call_id: str) -> GenUIStreamRecord | None:
        return self._records.pop(call_id, None)


def _safe_error_summary(value: Any) -> str:
    text = content_to_text(value).strip()
    if not text:
        return ""
    return sanitize_text(redact_secret_text(text))[:500]


def _extract_tool_message_parts(output: Any) -> tuple[str | None, str, Any]:
    """从 ToolMessage 或等价序列化结构读取 (status, content_text, artifact)。"""

    if isinstance(output, ToolMessage):
        return (
            getattr(output, "status", None),
            content_to_text(output.content),
            getattr(output, "artifact", None),
        )
    if isinstance(output, Mapping):
        if output.get("type") == "constructor" and isinstance(output.get("kwargs"), Mapping):
            return _extract_tool_message_parts(output["kwargs"])
        if "status" in output or "artifact" in output or "content" in output:
            return (
                str(output["status"]) if output.get("status") is not None else None,
                content_to_text(output.get("content", "")),
                output.get("artifact"),
            )
        if "messages" in output and isinstance(output["messages"], list):
            for item in reversed(output["messages"]):
                status, text, artifact = _extract_tool_message_parts(item)
                if status is not None or artifact is not None or text:
                    return status, text, artifact
    update = getattr(output, "update", None)
    if isinstance(update, Mapping):
        return _extract_tool_message_parts(update)
    if hasattr(output, "artifact") or hasattr(output, "status"):
        return (
            getattr(output, "status", None),
            content_to_text(getattr(output, "content", "")),
            getattr(output, "artifact", None),
        )
    return None, content_to_text(output), None


class GenUIArtifactTransformer(StreamTransformer):
    """在脱敏投影之后处理根命名空间原始 `tools` 与 `updates` 事件，提取 GenUI 状态与 artifact。"""

    before_builtins: ClassVar[bool] = False
    required_stream_modes: ClassVar[tuple[str, ...]] = ("tools", "updates")

    def __init__(
        self,
        scope: tuple[str, ...] = (),
        *,
        collector: GenUIArtifactCollector,
    ) -> None:
        super().__init__(scope)
        self._collector = collector

    def init(self) -> dict[str, Any]:
        return {}

    def process(self, event: ProtocolEvent) -> bool:
        if event["method"] not in {"tools", "updates"}:
            return True
        if self.scope or event["params"].get("namespace"):
            # 仅消费根命名空间，子 Agent 永不投影 GenUI 卡片。
            return True
        data = event["params"].get("data")
        if not isinstance(data, Mapping):
            return True
        if event["method"] == "updates":
            self._collector.record_tool_updates(data)
            return True
        kind = data.get("event")
        call_id = str(data.get("tool_call_id") or "")
        if not call_id:
            return True
        if kind == "tool-started":
            tool_name = str(data.get("tool_name") or "")
            self._collector.record_started(call_id, tool_name, data.get("input"))
        elif kind == "tool-finished":
            self._collector.record_finished(call_id, data.get("output"))
        elif kind == "tool-error":
            self._collector.record_error(call_id, data.get("message"))
        return True

    def finalize(self) -> None:
        return None

    def fail(self, err: BaseException) -> None:  # noqa: ARG002
        return None


def fallback_content_for_ui_only(ui_specs: Iterable[Mapping[str, Any]] | None) -> str:
    """仅有卡片而无模型正文时的终态收尾文案。"""

    specs = [spec for spec in (ui_specs or ()) if isinstance(spec, Mapping)]
    if not specs:
        return ""
    titles = [
        sanitize_text(redact_secret_text(str(spec.get("title") or ""))).strip()[:60]
        for spec in specs
    ]
    titles = [t for t in titles if t]
    if not titles:
        return "已生成可视化界面。"
    return f"已生成可视化界面（{'、'.join(titles[:3])}）。"


def _step_display_text(step: Mapping[str, Any]) -> str:
    if "content_blocks" in step and isinstance(step["content_blocks"], list):
        return "".join(str(block.get("text", "")) for block in step["content_blocks"] if isinstance(block, Mapping))
    return str(step.get("content", ""))


def _trim_step_text_once(step: dict[str, Any]) -> bool:
    content = _step_display_text(step)
    if content in {"", TRUNCATION_MARKER}:
        return False
    if step.get("truncated") and content.endswith(TRUNCATION_MARKER):
        content = content[: -len(TRUNCATION_MARKER)]
    remove = min(max(1024, len(content) // 10), max(1, len(content) // 2))
    keep = max(0, len(content) - remove)
    step["content"] = content[:keep] + TRUNCATION_MARKER
    if "content_blocks" in step and isinstance(step["content_blocks"], list):
        bounded = []
        remaining = keep
        for block in step["content_blocks"]:
            if remaining <= 0:
                break
            value = str(block.get("text", ""))[:remaining]
            bounded.append({"type": block.get("type", "text"), "text": value})
            remaining -= len(value)
        if bounded:
            bounded[-1]["text"] += TRUNCATION_MARKER
        else:
            kind = step["content_blocks"][0].get("type", "text") if step["content_blocks"] else "text"
            bounded.append({"type": kind, "text": TRUNCATION_MARKER})
        step["content_blocks"] = bounded
    step["truncated"] = True
    return True


def enforce_assistant_steps_text_budget(
    steps: list[dict[str, Any]],
    *,
    max_total_bytes: int = MAX_ASSISTANT_STEPS_BYTES,
) -> int:
    """保持纯执行轨迹 assistant_steps 不超过字节上限（ui_specs 已独立存储，无需混合裁剪）。"""

    total = compact_json_bytes(steps)
    if total <= max_total_bytes:
        return total

    for step in steps:
        for tool in step.get("tool_calls", []) or []:
            if not isinstance(tool, dict):
                continue
            changed = False
            for field in ("result_preview", "args_preview"):
                if field in tool:
                    tool.pop(field, None)
                    changed = True
            if changed:
                step["truncated"] = True
                total = compact_json_bytes(steps)
                if total <= max_total_bytes:
                    return total

    while (total := compact_json_bytes(steps)) > max_total_bytes:
        non_final = [
            s for s in steps
            if not s.get("is_final") and _step_display_text(s) not in {"", TRUNCATION_MARKER}
        ]
        candidates = non_final or [
            s for s in steps if _step_display_text(s) not in {"", TRUNCATION_MARKER}
        ]
        if not candidates or not _trim_step_text_once(max(candidates, key=lambda item: len(_step_display_text(item)))):
            break

    if total <= max_total_bytes:
        return total

    for step in steps:
        for tool in step.get("tool_calls", []) or []:
            if isinstance(tool, dict) and tool.get("name") in SOURCE_TOOLS and isinstance(tool.get("knowledge_sources"), list):
                for card in tool["knowledge_sources"]:
                    if isinstance(card, dict):
                        for opt in ("warning", "heading", "title", "kind", "quote", "excerpt", "content", "text"):
                            card.pop(opt, None)
        step.pop("content_blocks", None)
        if (len(steps) > 1 or any(s.get("tool_calls") for s in steps)) and not step.get("is_final") and step.get("content"):
            step["content"] = ""
            step["truncated"] = True

    total = compact_json_bytes(steps)
    if total <= max_total_bytes:
        return total

    # 仍超限时裁剪旧知识库来源条目，整个 steps 至少保留一条 SOURCE_TOOLS 记录以维持引用白名单。
    source_lists = [
        (step, tool.get("knowledge_sources"))
        for step in steps
        for tool in (step.get("tool_calls") or [])
        if isinstance(tool, dict) and tool.get("name") in SOURCE_TOOLS and isinstance(tool.get("knowledge_sources"), list)
    ]
    total_sources = sum(len(lst) for _, lst in source_lists)
    for step, sources in source_lists:
        if not sources:
            continue
        while sources and total_sources > 1 and compact_json_bytes(steps) > max_total_bytes:
            drop = min(max(1, len(sources) // 4), total_sources - 1)
            del sources[:drop]
            total_sources -= drop
            step["truncated"] = True
        if compact_json_bytes(steps) <= max_total_bytes:
            return compact_json_bytes(steps)
    # 极端情况下若仍超上限，删除不含知识来源的最旧非终态步骤。
    idx = 0
    while len(steps) > 1 and compact_json_bytes(steps) > max_total_bytes and idx < len(steps) - 1:
        step = steps[idx]
        has_sources = any(
            isinstance(t, dict) and t.get("name") in SOURCE_TOOLS and t.get("knowledge_sources")
            for t in (step.get("tool_calls") or ())
        )
        if not step.get("is_final") and not has_sources:
            del steps[idx]
            steps[-1]["truncated"] = True
            continue
        idx += 1
    return compact_json_bytes(steps)


__all__ = [
    "GenUIArtifactCollector",
    "GenUIArtifactTransformer",
    "GenUIStreamRecord",
    "TRUNCATION_MARKER",
    "enforce_assistant_steps_text_budget",
    "extract_ui_title_from_args",
    "fallback_content_for_ui_only",
]
