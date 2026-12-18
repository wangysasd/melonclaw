"""从模型协议事件报告生成阶段；完整转发模型文本，工具参数只报告生成阶段。"""

from collections.abc import AsyncIterator
from typing import Any

from melonclaw.output.stream_redaction import StreamingRedactor


async def model_text_with_activity(
    message_stream: Any, output: Any, *, report_activity: bool,
) -> AsyncIterator[tuple[str, str]]:
    """按原始事件顺序消费文本与工具参数，避免等待整条 AIMessage 才显示活动。"""

    phase = None
    file_call = False
    redactor = StreamingRedactor()
    content_kind = "text"

    def render(kind, fragment):
        nonlocal content_kind
        previous = redactor.pending
        visible = redactor.feed(fragment)
        # 换块不能强制 flush，普通文本仍归原块。无法分开的遮盖残片归起始块。
        if previous and kind != content_kind:
            if visible.startswith(previous):
                yield content_kind, previous
                visible = visible[len(previous):]
            elif not visible:
                return
            else:
                yield content_kind, visible
                visible = ""
        content_kind = kind
        if visible:
            yield kind, visible

    async for event in message_stream:
        event_name = event.get("event")
        if event_name == "content-block-start":
            content = event.get("content", {})
            if isinstance(content, dict) and content.get("type") in {"tool_call_chunk", "tool_call"}:
                file_call = file_call or content.get("name") in {"write_file", "edit_file"}
                next_phase = "preparing_file" if file_call else "preparing_tools"
                if report_activity and next_phase != phase:
                    await output.put({"type": "run_phase", "phase": next_phase})
                    phase = next_phase
            continue
        if event_name != "content-block-delta":
            continue
        delta = event.get("delta", {})
        kind = delta.get("type")
        if kind == "text-delta":
            text = delta.get("text", "")
            if text:
                if report_activity and phase != "responding":
                    await output.put({"type": "run_phase", "phase": "responding"})
                phase = "responding"
                for frame in render("text", text):
                    yield frame
            continue
        next_phase = None
        if kind == "reasoning-delta":
            next_phase = "thinking"
            reasoning = delta.get("reasoning", "")
            if reasoning:
                if report_activity and next_phase != phase:
                    await output.put({"type": "run_phase", "phase": next_phase})
                phase = next_phase
                for frame in render("reasoning", reasoning):
                    yield frame
            continue
        if kind == "tool-call-delta":
            next_phase = "preparing_file" if file_call else "preparing_tools"
        elif kind == "block-delta":
            fields = delta.get("fields", {})
            if fields.get("type") == "tool_call_chunk":
                # 名称通常只出现在首片；后续参数片沿用当前消息的文件生成阶段。
                file_call = file_call or fields.get("name") in {"write_file", "edit_file"}
                next_phase = "preparing_file" if file_call else "preparing_tools"
        if report_activity and next_phase and next_phase != phase:
            await output.put({"type": "run_phase", "phase": next_phase})
            phase = next_phase
    tail = redactor.feed("", final=True)
    if tail:
        yield content_kind, tail
