"""根 Agent assistant steps 与独立 ui_specs 的纯内存投影与终态归约。

一个 step 对应一次根 Agent 的 AIMessage。执行轨迹（steps）与可视化卡片（ui_specs）
分离维护：tool_calls 只保存轻量 ui_id / ui_title 摘要，完整 ui_spec 由 ui_specs 列表承载。
"""

from __future__ import annotations

import copy
from collections import OrderedDict
from time import time
from typing import Any

from melonclaw.core.genui_catalog import (
    MAX_ASSISTANT_STEPS_BYTES,
    compact_json_bytes,
)
from melonclaw.output.content import answer_text, content_to_text, display_blocks
from melonclaw.output.formatting import _decode_tool_args, _preview, sanitize_text
from melonclaw.output.ui_specs import (
    TRUNCATION_MARKER,
    enforce_assistant_steps_text_budget,
)

TOOL_STATUSES = frozenset({"queued", "running", "completed", "failed", "waiting", "unknown"})
MAX_STEP_TEXT = 120 * 1024
MAX_STEPS_BYTES = MAX_ASSISTANT_STEPS_BYTES
MAX_PENDING_CALLS = 128


def _now_ms() -> int:
    """epoch 毫秒只记录观测时间；运行耗时优先使用单调时钟 duration_ms。"""

    return int(time() * 1000)


def _copy_steps(steps: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return copy.deepcopy(steps or [])


def _text(value: Any) -> str:
    return sanitize_text(content_to_text(value))


def _step_answer_text(step: dict[str, Any]) -> str:
    content = answer_text(step.get("content_blocks", step.get("content", "")))
    return "" if step.get("truncated") and content.strip() == TRUNCATION_MARKER.strip() else content


def _tool_snapshot(
    call_id: str,
    name: str,
    batch_index: int,
    *,
    args: Any = None,
    args_preview: str | None = None,
    result_preview: str | None = None,
    status: str = "running",
    error: str | None = None,
    started_at: int | None = None,
    completed_at: int | None = None,
    ui_id: str | None = None,
    ui_title: str | None = None,
) -> dict[str, Any]:
    tool_status = status if status in TOOL_STATUSES else "unknown"
    result: dict[str, Any] = {
        "call_id": call_id,
        "name": sanitize_text(name) or "unknown",
        "batch_index": batch_index,
        "status": tool_status,
    }
    if args_preview is not None:
        result["args_preview"] = _preview(args_preview)
    elif args is not None:
        result["args_preview"] = _preview(_decode_tool_args(args))
    if result_preview is not None:
        result["result_preview"] = _preview(result_preview)
    if error:
        result["error"] = sanitize_text(str(error))
    if ui_id:
        result["ui_id"] = ui_id
    if ui_title:
        result["ui_title"] = sanitize_text(ui_title)[:120]
    if started_at is not None:
        result["started_at"] = int(started_at)
    if completed_at is not None:
        result["completed_at"] = int(completed_at)
    return result


def _step_status_from_tools(
    tool_calls: list[dict[str, Any]],
    fallback: str,
) -> str:
    if not tool_calls:
        return fallback
    statuses = {str(tool.get("status", "unknown")) for tool in tool_calls}
    if "queued" in statuses:
        return "running"
    for status in ("running", "waiting", "failed", "unknown"):
        if status in statuses:
            return status
    return "completed"


class AssistantStepAccumulator:
    """维护一条 assistant 消息内的有序 steps 与独立的 ui_specs 列表。"""

    def __init__(
        self,
        *,
        message_id: str,
        run_id: str,
        steps: list[dict[str, Any]] | None = None,
        ui_specs: list[dict[str, Any]] | None = None,
    ) -> None:
        self.message_id = message_id
        self.run_id = run_id or message_id
        self.steps = _copy_steps(steps)
        self.ui_specs: list[dict[str, Any]] = copy.deepcopy(ui_specs or [])
        self._total_bytes = compact_json_bytes(self.steps)
        self._current_step_id: str | None = None
        self._tool_step_id: str | None = None
        self._call_to_step: dict[str, str] = {}
        self._pending_calls: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._pending_results: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._accepted_ui_ids: dict[str, str] = {}
        self._emitted_ui_ids: set[str] = set()
        self._hydrate_indexes()

    def _hydrate_indexes(self) -> None:
        for index, spec in enumerate(self.ui_specs):
            if isinstance(spec, dict) and spec.get("ui_id"):
                self._accepted_ui_ids[str(spec["ui_id"])] = f"persisted:{index}"
        for step in self.steps:
            step_id = str(step.get("id", ""))
            if not step_id:
                continue
            for tool in step.get("tool_calls", []) or []:
                call_id = str(tool.get("call_id", ""))
                if call_id:
                    self._call_to_step[call_id] = step_id
                    if tool.get("status") in {"queued", "running", "waiting"}:
                        self._tool_step_id = step_id
                    if tool.get("ui_id"):
                        self._accepted_ui_ids[str(tool["ui_id"])] = call_id
            self._current_step_id = step_id

    def _step(self, step_id: str) -> dict[str, Any] | None:
        return next((item for item in self.steps if item.get("id") == step_id), None)

    def _step_for_call(self, call_id: str) -> dict[str, Any] | None:
        step_id = self._call_to_step.get(call_id)
        if step_id:
            return self._step(step_id)
        current = self._step(self._current_step_id) if self._current_step_id else None
        if current is not None and current.get("status") == "streaming":
            return current
        if self._tool_step_id:
            return self._step(self._tool_step_id)
        return None

    def _bounded_pending(self, target: OrderedDict[str, dict[str, Any]], key: str, value: dict[str, Any]) -> None:
        target[key] = value
        while len(target) > MAX_PENDING_CALLS:
            evict_key = next(
                (k for k, v in target.items() if not isinstance(v.get("ui_spec"), dict)),
                None,
            )
            if evict_key is None:
                break
            target.pop(evict_key, None)

    def start_step(self, *, source_message_id: str | None = None) -> dict[str, Any]:
        ordinal = max((int(item.get("ordinal", -1)) for item in self.steps), default=-1) + 1
        step_id = f"{self.run_id}:step:{ordinal}"
        step = {
            "id": step_id,
            "ordinal": ordinal,
            "content": "",
            "status": "streaming",
            "is_final": False,
            "tool_calls": [],
        }
        if source_message_id:
            step["source_message_id"] = source_message_id
        self.steps.append(step)
        self._current_step_id = step_id
        self._enforce_total_limit()
        return {
            "type": "assistant_step_started",
            "message_id": self.message_id,
            "step": copy.deepcopy(step),
        }

    def _append_text(self, step_id: str, delta: str) -> str:
        step = self._step(step_id)
        if step is None or not delta:
            return ""
        existing = str(step.get("content", ""))
        available = max(0, MAX_STEP_TEXT - len(existing))
        visible = sanitize_text(delta[:available])
        newly_truncated = len(delta) > available and not step.get("truncated")
        if len(delta) > available:
            step["truncated"] = True
        step["content"] = existing + visible
        if visible:
            self._total_bytes += len(visible.encode("utf-8")) + 4
        if newly_truncated or self._total_bytes >= MAX_STEPS_BYTES:
            self._enforce_total_limit()
        return visible

    def project_text_delta(self, step_id: str, value: Any, *, kind: str = "text") -> dict[str, Any] | None:
        text = content_to_text(value)
        if not text:
            return None
        step = self._step(step_id)
        if step is None:
            return None
        before = str(step.get("content", ""))
        delta = self._append_text(step_id, text)
        if not delta:
            return None
        if kind == "reasoning" or "content_blocks" in step:
            blocks = step.setdefault("content_blocks", [{"type": "text", "text": before}] if before else [])
            if blocks and blocks[-1]["type"] == kind:
                blocks[-1]["text"] += delta
            else:
                blocks.append({"type": kind, "text": delta})
            self._total_bytes += len(delta.encode("utf-8")) + 32
            if self._total_bytes >= MAX_STEPS_BYTES:
                self._enforce_total_limit()
        return {
            "type": "assistant_text_delta",
            "message_id": self.message_id,
            "step_id": step_id,
            "delta": delta,
            "content_kind": kind,
        }

    def _ensure_tool(
        self,
        step: dict[str, Any],
        *,
        call_id: str,
        name: str,
        batch_index: int,
        args: Any = None,
        args_preview: str | None = None,
        status: str = "running",
        started_at: int | None = None,
        ui_id: str | None = None,
        ui_title: str | None = None,
    ) -> dict[str, Any]:
        tools = step.setdefault("tool_calls", [])
        existing = next((item for item in tools if item.get("call_id") == call_id), None)
        if existing is None:
            existing = _tool_snapshot(
                call_id,
                name,
                batch_index,
                args=args,
                args_preview=args_preview,
                status=status,
                started_at=started_at,
                ui_id=ui_id,
                ui_title=ui_title,
            )
            tools.append(existing)
            tools.sort(key=lambda item: int(item.get("batch_index", 0)))
        else:
            existing["name"] = sanitize_text(name) or existing.get("name", "unknown")
            if status == "queued":
                existing["batch_index"] = batch_index
            if args_preview is not None:
                existing["args_preview"] = _preview(args_preview)
            elif args is not None:
                existing["args_preview"] = _preview(_decode_tool_args(args))
            if ui_id and not existing.get("ui_id"):
                existing["ui_id"] = ui_id
            if ui_title and not existing.get("ui_title"):
                existing["ui_title"] = sanitize_text(ui_title)[:120]
            if status in TOOL_STATUSES and existing.get("status") not in {"completed", "failed"}:
                if status != "queued" or existing.get("status") == "queued":
                    existing["status"] = status
            if started_at is not None and "started_at" not in existing:
                existing["started_at"] = int(started_at)
        self._call_to_step[call_id] = str(step["id"])
        self._tool_step_id = str(step["id"])
        pending = self._pending_results.pop(call_id, None)
        if pending:
            self._update_tool_result(existing, pending)
        return existing

    def project_tool_call(
        self,
        *,
        call_id: str,
        name: str,
        batch_index: int | None = None,
        args: Any = None,
        args_preview: str | None = None,
        step_id: str | None = None,
        started_at: int | None = None,
        status: str = "running",
        ui_title: str | None = None,
    ) -> dict[str, Any] | None:
        step = self._step(step_id) if step_id else self._step_for_call(call_id)
        if step is None:
            self._bounded_pending(
                self._pending_calls,
                call_id,
                {
                    "call_id": call_id,
                    "name": name,
                    "batch_index": batch_index or 0,
                    "status": status,
                    "args": args,
                    "args_preview": args_preview,
                    "ui_title": ui_title,
                    "started_at": (started_at if started_at is not None else _now_ms()) if status == "running" else None,
                },
            )
            return None
        tool = self._ensure_tool(
            step,
            call_id=call_id,
            name=name,
            batch_index=batch_index if batch_index is not None else len(step.get("tool_calls", [])),
            args=args,
            args_preview=args_preview,
            status=status,
            started_at=(started_at if started_at is not None else _now_ms()) if status == "running" else None,
            ui_title=ui_title,
        )
        step["status"] = "running"
        self._enforce_total_limit()
        return {
            "type": "assistant_tool_call",
            "message_id": self.message_id,
            "step_id": str(step["id"]),
            "call": copy.deepcopy(tool),
        }

    def _accept_ui_spec(self, call_id: str, ui_spec: dict[str, Any]) -> tuple[bool, dict[str, Any] | None]:
        ui_id = str(ui_spec.get("ui_id") or "")
        if not ui_id:
            return False, None
        owner = self._accepted_ui_ids.get(ui_id)
        if owner is not None and owner != call_id:
            return False, None
        self._accepted_ui_ids[ui_id] = call_id
        if not any(isinstance(s, dict) and s.get("ui_id") == ui_id for s in self.ui_specs):
            self.ui_specs.append(copy.deepcopy(ui_spec))
        if ui_id in self._emitted_ui_ids:
            return True, None
        self._emitted_ui_ids.add(ui_id)
        return True, {
            "type": "assistant_ui_spec",
            "message_id": self.message_id,
            "call_id": call_id,
            "ui_spec": copy.deepcopy(ui_spec),
        }

    def _update_tool_result(self, tool: dict[str, Any], result: dict[str, Any]) -> dict[str, Any] | None:
        status = str(result.get("status", "unknown"))
        tool["status"] = status if status in TOOL_STATUSES else "unknown"
        if result.get("result_preview") is not None:
            tool["result_preview"] = _preview(str(result["result_preview"]))
        if "knowledge_sources" in result:
            tool["knowledge_sources"] = copy.deepcopy(result["knowledge_sources"])
        if result.get("ui_id"):
            tool["ui_id"] = str(result["ui_id"])
        if result.get("ui_title"):
            tool["ui_title"] = sanitize_text(str(result["ui_title"]))[:120]
        ui_event: dict[str, Any] | None = None
        ui_spec = result.get("ui_spec")
        if isinstance(ui_spec, dict) and tool["status"] == "completed":
            call_id = str(tool.get("call_id") or "")
            accepted, ui_event = self._accept_ui_spec(call_id, ui_spec)
            if not accepted:
                tool["status"] = "failed"
                tool["error"] = "GENUI_ID_CONFLICT: 卡片编号与已接纳卡片冲突。"
            else:
                tool["ui_id"] = str(ui_spec["ui_id"])
                if ui_spec.get("title"):
                    tool["ui_title"] = sanitize_text(str(ui_spec["title"]))[:120]
        if result.get("error"):
            tool["error"] = sanitize_text(str(result["error"]))
        completed_at = result.get("completed_at")
        tool["completed_at"] = int(completed_at) if completed_at is not None else _now_ms()
        if result.get("duration_ms") is not None:
            tool["duration_ms"] = max(0, int(result["duration_ms"]))
        return ui_event

    def project_tool_result_events(
        self,
        *,
        call_id: str,
        result: Any = None,
        status: str = "completed",
        error: str | None = None,
        step_id: str | None = None,
        completed_at: int | None = None,
        duration_ms: int | None = None,
        knowledge_sources: list[dict[str, Any]] | None = None,
        ui_title: str | None = None,
        ui_spec: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        step = self._step(step_id) if step_id else self._step_for_call(call_id)
        result_preview = _preview(result) if result is not None else None
        result_data: dict[str, Any] = {
            "result_preview": result_preview,
            "status": status,
            "error": error,
            "completed_at": completed_at if completed_at is not None else _now_ms(),
        }
        if duration_ms is not None:
            result_data["duration_ms"] = duration_ms
        if knowledge_sources is not None:
            result_data["knowledge_sources"] = knowledge_sources
        if ui_title is not None:
            result_data["ui_title"] = ui_title
        if ui_spec is not None:
            result_data["ui_spec"] = copy.deepcopy(ui_spec)
        if step is None:
            self._bounded_pending(self._pending_results, call_id, result_data)
            return []
        tool = next((item for item in step.get("tool_calls", []) if item.get("call_id") == call_id), None)
        if tool is None:
            pending = self._pending_calls.pop(call_id, None) or {}
            tool = self._ensure_tool(
                step,
                call_id=call_id,
                name=str(pending.get("name", "unknown")),
                batch_index=int(pending.get("batch_index", len(step.get("tool_calls", [])))),
                args=pending.get("args"),
                args_preview=pending.get("args_preview"),
                started_at=pending.get("started_at"),
                ui_title=pending.get("ui_title") or ui_title,
            )
        ui_event = self._update_tool_result(tool, result_data)
        if step.get("status") != "streaming":
            step["status"] = _step_status_from_tools(
                step.get("tool_calls", []),
                str(step.get("status", "unknown")),
            )
        self._enforce_total_limit()
        events: list[dict[str, Any]] = [
            {
                "type": "assistant_tool_result",
                "message_id": self.message_id,
                "step_id": str(step["id"]),
                "call_id": call_id,
                "result": copy.deepcopy(tool),
            }
        ]
        if ui_event is not None:
            events.append(ui_event)
        return events

    def project_tool_result(
        self,
        *,
        call_id: str,
        result: Any = None,
        status: str = "completed",
        error: str | None = None,
        step_id: str | None = None,
        completed_at: int | None = None,
        duration_ms: int | None = None,
        knowledge_sources: list[dict[str, Any]] | None = None,
        ui_title: str | None = None,
        ui_spec: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        events = self.project_tool_result_events(
            call_id=call_id,
            result=result,
            status=status,
            error=error,
            step_id=step_id,
            completed_at=completed_at,
            duration_ms=duration_ms,
            knowledge_sources=knowledge_sources,
            ui_title=ui_title,
            ui_spec=ui_spec,
        )
        return events[0] if events else None

    def complete_step(
        self,
        step_id: str,
        *,
        content: Any = "",
        tool_calls: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        step = self._step(step_id)
        if step is None:
            return []
        full_text = _text(content)
        blocks = display_blocks(content)
        if any(block["type"] == "reasoning" for block in blocks):
            available = MAX_STEP_TEXT
            bounded = []
            for block in blocks:
                value = sanitize_text(block["text"][:available])
                if value:
                    bounded.append({"type": block["type"], "text": value})
                    available -= len(value)
            step["content_blocks"] = bounded
        if full_text:
            step["content"] = full_text[:MAX_STEP_TEXT]
            if len(full_text) > MAX_STEP_TEXT:
                step["truncated"] = True
        emitted_tools: list[dict[str, Any]] = []
        pending_calls = list(self._pending_calls.values())
        self._pending_calls.clear()
        for index, call in enumerate([*pending_calls, *(tool_calls or [])]):
            if not isinstance(call, dict):
                continue
            call_id = str(call.get("id") or call.get("call_id") or f"{step_id}:tool:{index}")
            tool_name = str(call.get("name") or "unknown")
            event = self.project_tool_call(
                call_id=call_id,
                name=tool_name,
                batch_index=int(call.get("batch_index", index)),
                args=call.get("args"),
                args_preview=call.get("args_preview"),
                step_id=step_id,
                started_at=call.get("started_at"),
                status=call.get("status", "queued"),
                ui_title=call.get("ui_title"),
            )
            if event is not None:
                emitted_tools.append(event)
                tool_record = next(
                    (item for item in step.get("tool_calls", []) if item.get("call_id") == call_id),
                    None,
                )
                if tool_record and tool_record.get("status") in {"completed", "failed", "waiting", "unknown"}:
                    emitted_tools.append(
                        {
                            "type": "assistant_tool_result",
                            "message_id": self.message_id,
                            "step_id": step_id,
                            "call_id": call_id,
                            "result": copy.deepcopy(tool_record),
                        }
                    )
                    if tool_record.get("ui_id"):
                        ui_id = str(tool_record["ui_id"])
                        spec = next(
                            (s for s in self.ui_specs if isinstance(s, dict) and s.get("ui_id") == ui_id),
                            None,
                        )
                        if spec is not None and ui_id not in self._emitted_ui_ids:
                            self._emitted_ui_ids.add(ui_id)
                            emitted_tools.append(
                                {
                                    "type": "assistant_ui_spec",
                                    "message_id": self.message_id,
                                    "call_id": call_id,
                                    "ui_spec": copy.deepcopy(spec),
                                }
                            )
        step["status"] = _step_status_from_tools(step.get("tool_calls", []), "completed")
        self._enforce_total_limit()
        self._current_step_id = step_id
        return [
            *emitted_tools,
            {
                "type": "assistant_step_completed",
                "message_id": self.message_id,
                "step_id": step_id,
                "content": step.get("content", ""),
                "tool_calls": copy.deepcopy(step.get("tool_calls", [])),
                "status": step["status"],
                "content_blocks": copy.deepcopy(step.get("content_blocks")),
            },
        ]

    def _enforce_total_limit(self) -> None:
        self._total_bytes = enforce_assistant_steps_text_budget(
            self.steps,
            max_total_bytes=MAX_STEPS_BYTES,
        )

    def apply_event(self, event: dict[str, Any]) -> None:
        event_type = event.get("type")
        if event_type == "assistant_ui_spec":
            spec = event.get("ui_spec")
            call_id = str(event.get("call_id") or "")
            if isinstance(spec, dict):
                self._accept_ui_spec(call_id or "event", spec)
            return
        if event_type == "assistant_step_started":
            step = copy.deepcopy(event.get("step") or {})
            if not step or any(item.get("id") == step.get("id") for item in self.steps):
                return
            self.steps.append(step)
            self._current_step_id = str(step.get("id"))
            self._enforce_total_limit()
            return
        step_id = str(event.get("step_id", ""))
        step = self._step(step_id)
        if step is None:
            return
        if event_type == "assistant_text_delta":
            self.project_text_delta(step_id, str(event.get("delta", "")), kind=event.get("content_kind", "text"))
        elif event_type == "assistant_tool_call":
            call = event.get("call") or {}
            self._ensure_tool(
                step,
                call_id=str(call.get("call_id", "unknown")),
                name=str(call.get("name", "unknown")),
                batch_index=int(call.get("batch_index", len(step.get("tool_calls", [])))),
                args_preview=call.get("args_preview"),
                status=str(call.get("status", "running")),
                started_at=call.get("started_at"),
                ui_id=call.get("ui_id"),
                ui_title=call.get("ui_title"),
            )
        elif event_type == "assistant_tool_result":
            result = event.get("result") or {}
            call_id = str(event.get("call_id", result.get("call_id", "")))
            tool = next((item for item in step.get("tool_calls", []) if item.get("call_id") == call_id), None)
            if tool is not None:
                self._update_tool_result(tool, result)
                if step.get("status") != "streaming":
                    step["status"] = _step_status_from_tools(
                        step.get("tool_calls", []),
                        str(step.get("status", "unknown")),
                    )
        elif event_type == "assistant_step_completed":
            step["content"] = sanitize_text(str(event.get("content", "")))[:MAX_STEP_TEXT]
            step["tool_calls"] = copy.deepcopy(event.get("tool_calls") or [])
            step["status"] = event.get("status", step.get("status", "completed"))
            if event.get("content_blocks") is not None:
                step["content_blocks"] = copy.deepcopy(event["content_blocks"])
            for tool in step["tool_calls"]:
                self._call_to_step[str(tool.get("call_id", ""))] = step_id
        if event_type != "assistant_text_delta":
            self._enforce_total_limit()

    def terminal_snapshot(self, *, status: str, final_content: str | None = None) -> list[dict[str, Any]]:
        if status == "completed":
            content = _text(final_content or "")
            candidate = None
            for step in reversed(self.steps):
                if not step.get("tool_calls") and _step_answer_text(step).strip():
                    candidate = step
                    break
            if candidate is None and content:
                self.start_step()
                candidate = self.steps[-1]
            if candidate is not None:
                if content:
                    candidate["content"] = content[:MAX_STEP_TEXT]
                candidate["is_final"] = True
            for step in self.steps:
                if step is not candidate:
                    step["is_final"] = False
                if step.get("status") in {"streaming", "running", "waiting"}:
                    step["status"] = "completed"
        elif status == "interrupted":
            for step in self.steps:
                if step.get("status") in {"streaming", "running"}:
                    step["status"] = "waiting"
                for tool in step.get("tool_calls", []) or []:
                    if tool.get("status") in {"queued", "running"}:
                        tool["status"] = "waiting"
        else:
            for step in self.steps:
                if step.get("status") in {"streaming", "running", "waiting"}:
                    step["status"] = "failed" if status == "failed" else "unknown"
                for tool in step.get("tool_calls", []) or []:
                    if tool.get("status") in {"queued", "running", "waiting"}:
                        tool["status"] = "unknown"
        self._enforce_total_limit()
        return _copy_steps(self.steps)

    def visible_content(self) -> str:
        for step in reversed(self.steps):
            if not step.get("tool_calls"):
                content = _step_answer_text(step)
                if content.strip():
                    return content
        return ""


def events_from_snapshot(
    message_id: str,
    steps: list[dict[str, Any]],
    ui_specs: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """把历史 steps 与 ui_specs 展开成 SSE 事件，供幂等回执重放。"""

    events: list[dict[str, Any]] = []
    specs_by_id = {
        str(spec["ui_id"]): spec
        for spec in (ui_specs or ())
        if isinstance(spec, dict) and spec.get("ui_id")
    }
    call_id_by_ui_id: dict[str, str] = {}
    for step in sorted(steps, key=lambda item: int(item.get("ordinal", 0))):
        events.append(
            {
                "type": "assistant_step_started",
                "message_id": message_id,
                "step": copy.deepcopy(step),
            }
        )
        if step.get("content"):
            events.append({
                "type": "assistant_text_delta",
                "message_id": message_id,
                "step_id": step["id"],
                "delta": step["content"],
            })
        for tool in sorted(step.get("tool_calls", []) or [], key=lambda item: int(item.get("batch_index", 0))):
            events.append({
                "type": "assistant_tool_call",
                "message_id": message_id,
                "step_id": step["id"],
                "call": copy.deepcopy(tool),
            })
            if tool.get("status") in {"completed", "failed", "waiting", "unknown"}:
                events.append({
                    "type": "assistant_tool_result",
                    "message_id": message_id,
                    "step_id": step["id"],
                    "call_id": tool["call_id"],
                    "result": copy.deepcopy(tool),
                })
                ui_id = str(tool.get("ui_id") or "")
                if ui_id and ui_id not in call_id_by_ui_id:
                    call_id_by_ui_id[ui_id] = str(tool["call_id"])
        events.append({
            "type": "assistant_step_completed",
            "message_id": message_id,
            "step_id": step["id"],
            "content": step.get("content", ""),
            "tool_calls": copy.deepcopy(step.get("tool_calls") or []),
            "status": step.get("status", "completed"),
            "content_blocks": copy.deepcopy(step.get("content_blocks")),
        })
    for ui_id, spec in specs_by_id.items():
        events.append({
            "type": "assistant_ui_spec",
            "message_id": message_id,
            "call_id": call_id_by_ui_id.get(ui_id, ""),
            "ui_spec": copy.deepcopy(spec),
        })
    return events


__all__ = ["AssistantStepAccumulator", "events_from_snapshot"]
