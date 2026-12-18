"""执行过程的展示快照与耗时记录，与业务收尾事务分离。"""

import copy
from dataclasses import dataclass, fields
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from melonclaw.output.assistant_steps import AssistantStepAccumulator
from melonclaw.output.formatting import _preview

DISPLAY_EVENT_TYPES = frozenset(
    {
        "model_usage",
        "context_usage",
        "subagent_started",
        "subagent_text",
        "subagent_tool_call",
        "subagent_tool_result",
        "subagent_completed",
        "subagent_failed",
    }
)


class ExecutionTrace:
    def __init__(self, preparation_ms: int, timings: dict[str, Any] | None = None,
                 events: list[dict[str, Any]] | None = None) -> None:
        self.events: list[dict[str, Any]] = copy.deepcopy(events) if events else []
        self.timings = copy.deepcopy(timings) if timings else {"preparation_ms": 0, "activities": []}
        self.timings["preparation_ms"] += preparation_ms

    def remember(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "run_activity":
            activities = self.timings["activities"]
            previous = next((item for item in activities if item["id"] == event["id"]), None)
            if previous is not None:
                previous.update(event)
            elif len(activities) < 128:
                activities.append(dict(event))
            return
        if kind not in DISPLAY_EVENT_TYPES:
            return
        if kind in {"model_usage", "context_usage"}:
            key = "call_id" if kind == "model_usage" else "scope"
            previous = next((item for item in self.events if item.get("type") == kind and item.get(key) == event.get(key)), None)
            if previous is not None:
                previous.update(event)
                return
        if kind == "subagent_text":
            for previous in reversed(self.events):
                if previous.get("subagent_id") != event.get("subagent_id"):
                    continue
                if previous.get("type") == kind and previous.get("content_kind") == event.get("content_kind"):
                    previous["text"] = _preview(f"{previous.get('text', '')}{event.get('text', '')}", limit=12000)
                    return
                break
        self.events.append(dict(event))

    def metadata(self) -> dict[str, Any]:
        return {"events": self.events, "timings": self.timings}

    def close(self) -> None:
        for event in self.events:
            if event.get("type") == "model_usage" and event.get("status") == "started":
                event["status"] = "unknown"
        for activity in self.timings["activities"]:
            if activity["status"] == "started":
                activity["status"] = "unknown"


@dataclass(frozen=True, slots=True)
class ExecutionEvent:
    event_id: str
    conversation_id: str
    message_id: str
    run_id: str
    sequence: int
    kind: str
    status: str | None
    step_id: str | None
    subagent_id: str | None
    parent_subagent_id: str | None
    parent_call_id: str | None
    call_id: str | None
    payload: dict[str, Any]

    def wire(self):
        # 回执、心跳和传输关闭独立于业务序号。避免 asdict 深拷贝整份终态快照。
        if self.kind == "done":
            return self.payload
        return {"type": "execution", **{field.name: getattr(self, field.name) for field in fields(self)}}


_TERMINALS = {
    "completed": "completed", "approval_required": "interrupted",
    "user_input_required": "interrupted", "error": "failed",
    "message_status": "unknown", "done": "closed",
}


class ExecutionProjection:
    """每次执行一个归约器。仅接收已脱敏展示事件，提交时冻结当前水位。"""

    def __init__(self, conversation_id, message_id, run_id, *, steps=None, ui_specs=None,
                 preparation_ms=0, timings=None, events=None):
        self.conversation_id = str(conversation_id)
        self.message_id = str(message_id)
        self.run_id = str(run_id or message_id)
        self.steps = AssistantStepAccumulator(
            message_id=self.message_id, run_id=self.run_id, steps=steps, ui_specs=ui_specs,
        )
        self.trace = ExecutionTrace(preparation_ms, timings, events)
        self.sequence = self.through = 0
        self.terminal = None
        self.closed = False

    def accept(self, payload, *, sequence=None, projected=False):
        """v3 生产者已经更新步骤。重放原始展示增量时才应用到步骤。"""
        kind = payload["type"]
        if self.closed or (self.terminal and kind != "done"):
            return None
        if payload.get("message_id") and str(payload["message_id"]) != self.message_id:
            raise ValueError("事件不属于当前助手消息。")
        seq = self.sequence + 1 if sequence is None else sequence
        if seq <= self.sequence:
            return None
        if seq != self.sequence + 1:
            raise ValueError("执行事件不连续，请重新读取快照。")
        if not projected:
            self.steps.apply_event(payload)
        self.trace.remember(payload)
        self.sequence = seq
        status = payload.get("status") or _TERMINALS.get(kind)
        if kind in _TERMINALS:
            self.terminal = self.terminal or status
            self.closed = kind == "done"
        identity = f"melonclaw/{self.conversation_id}/{self.message_id}/{self.run_id}/{seq}"
        return ExecutionEvent(
            str(uuid5(NAMESPACE_URL, identity)), self.conversation_id, self.message_id,
            self.run_id, seq, kind, status,
            payload.get("step_id") or (payload.get("step") or {}).get("id"),
            payload.get("subagent_id"), payload.get("parent_subagent_id"),
            payload.get("parent_call_id"),
            payload.get("call_id") or (payload.get("call") or {}).get("call_id") or payload.get("call_key"), payload,
        )

    def snapshot(self, **terminal):
        snapshot = self.steps.terminal_snapshot(**terminal)
        self.through = self.sequence
        return snapshot

    def freeze(self, **terminal):
        steps = self.snapshot(**terminal)
        return {
            "run_id": self.run_id, "through": self.through, "steps": steps,
            "observations": copy.deepcopy(self.trace.events),
            "timings": copy.deepcopy(self.trace.timings),
        }
