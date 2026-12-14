"""恢复沿用计时与内容顺序；推理独立保留，不能成为旧轮次最终答复。"""

import asyncio
from types import SimpleNamespace

from langchain_core.messages import AIMessage, HumanMessage

from melonclaw.output.assistant_steps import AssistantStepAccumulator
from melonclaw.output.execution_projection import ExecutionTrace
from melonclaw.services.execution_finalize import latest_root_assistant_text


def test_resume_timings_and_cancel_keep_completed_activities():
    previous = {"preparation_ms": 10, "activities": [{"id": "old", "kind": "model", "status": "completed", "duration_ms": 20}]}
    events = [{"type": "subagent_text", "subagent_id": "child", "content_kind": "reasoning", "text": "之前的分析"}]
    trace = ExecutionTrace(5, previous, events)
    trace.remember({"type": "subagent_tool_result", "subagent_id": "child", "content": "ok"})
    trace.remember({"type": "subagent_text", "subagent_id": "child", "content_kind": "text", "text": "之后的说明"})
    trace.remember({"type": "run_activity", "id": "new", "kind": "model", "status": "started"})
    trace.close()
    assert trace.timings["preparation_ms"] == 15
    assert [item["status"] for item in trace.timings["activities"]] == ["completed", "unknown"]
    assert len(previous["activities"]) == 1
    assert [event["type"] for event in trace.events] == ["subagent_text", "subagent_tool_result", "subagent_text"]
    assert len(events) == 1


def test_reasoning_deltas_replay_and_failure_do_not_reuse_old_answer():
    async def run():
        current = AIMessage(content=[{"type": "reasoning", "reasoning": "分析"}])

        async def aget_state(config):
            return SimpleNamespace(values={"messages": [AIMessage(content="旧答复"), HumanMessage(content="新需求"), current]})

        assert await latest_root_assistant_text(SimpleNamespace(aget_state=aget_state), {}) == ""
    asyncio.run(run())
    accumulator = AssistantStepAccumulator(message_id="a", run_id="r")
    step_id = accumulator.start_step()["step"]["id"]
    accumulator.apply_event({"type": "assistant_text_delta", "step_id": step_id, "content_kind": "reasoning", "delta": "分析"})
    assert accumulator.visible_content() == ""
    snapshot = accumulator.terminal_snapshot(status="failed")
    assert snapshot[0]["content_blocks"] == [{"type": "reasoning", "text": "分析"}]


def test_projection_rejects_repeated_source_and_out_of_order_but_retains_equal_deltas():
    import pytest

    from melonclaw.output.execution_projection import ExecutionProjection
    projection = ExecutionProjection("c", "m", "run")
    start = {"type": "assistant_step_started", "message_id": "m",
             "step": {"id": "s", "content_blocks": [], "tool_calls": [], "status": "started"}}
    item = projection.accept(start, sequence=1)
    assert item.event_id and item.conversation_id == "c"
    delta = {"type": "assistant_text_delta", "message_id": "m", "step_id": "s", "delta": "好"}
    assert projection.accept(delta, sequence=2)
    assert projection.accept(delta, sequence=2) is None
    with pytest.raises(ValueError):
        projection.accept(delta, sequence=4)
    assert projection.accept(delta, sequence=3)
    assert projection.steps.visible_content() == "好好"
    projection.snapshot(status="completed", final_content="好好")
    assert projection.through == 3
    projection.accept({"type": "completed", "message_id": "m"})
    assert projection.accept(delta) is None
    assert projection.accept({"type": "done"})
    assert projection.accept({"type": "done"}) is None


def test_shared_execution_frames_rebuild_history_and_terminal():
    import json
    from pathlib import Path

    from melonclaw.api.sse import encode_event
    from melonclaw.output.execution_projection import ExecutionProjection

    data = json.loads((Path(__file__).parent / "fixtures/phase4-execution.json").read_text())
    expected = json.loads((Path(__file__).parent / "fixtures/phase5-execution.json").read_text())
    saved = expected["history"]
    projection = ExecutionProjection("c1", "a1", "run")
    for sequence, payload in enumerate(data["live"], 1):
        if payload["type"] == "completed":
            frozen = projection.freeze(status="completed", final_content=payload["content"])
            assert frozen == saved["execution_snapshot"]
            payload = {**saved, "message_id": "a1", "type": "completed"}
        event = projection.accept(payload, sequence=sequence)
        wire = json.loads(encode_event(event.wire()).split(b"data: ")[1])
        if payload["type"] == "done":
            assert wire == payload
        else:
            assert wire["event_id"] == expected["event_ids"][sequence-1]
            assert wire["payload"] == payload and wire["sequence"] == sequence
    assert projection.steps.ui_specs == saved["ui_specs"] and saved["ui_specs"]
    assert projection.trace.metadata() == data["history"]["display_metadata"]
    assert data["live"][-2]["artifacts"] == saved["artifacts"]
    replay = ExecutionProjection("c1", "a1", "reload", steps=frozen["steps"],
                                 ui_specs=saved["ui_specs"], events=frozen["observations"])
    assert replay.snapshot(status="completed", final_content=saved["content"]) == frozen["steps"]
    assert replay.trace.events == frozen["observations"]
    data["terminals"]["question"] = expected["question"]
    for status, terminal in data["terminals"].items():
        status = "interrupted" if status == "question" else status
        turn = ExecutionProjection("c1", "a1", "run")
        for frame in data["live"][:data["disconnect_after"]]:
            turn.accept(frame)
        turn.accept(terminal)
        assert turn.terminal == status and turn.accept(data["live"][3]) is None
        if status == "interrupted":
            resumed = ExecutionProjection("c1", "a1", "new", steps=turn.snapshot(status=status))
            assert resumed.accept(data["resume"]).payload["resuming"]
            assert resumed.steps.steps[0]["status"] == "waiting"
