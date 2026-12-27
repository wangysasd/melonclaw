"""任务累计历史、请求投影、原文工具和有界摘要。"""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from pydantic import Field
from test_task_agent import Model, settings_for

from melonclaw.core.agent_context import AgentContext
from melonclaw.core.task_history import history_messages, merge_text_messages, source_digest
from melonclaw.middleware.task_context import TaskContextMiddleware
from melonclaw.services.task_history import RunHistoryProvider, prepare_history


class RecordingModel(Model):
    seen: list = Field(default_factory=list)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.seen.append(messages)
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


def test_merge_only_adjacent_plain_text_without_mutating_tool_protocol():
    first, second = AIMessage(content="第一集"), AIMessage(content="第二集")
    tool_call = AIMessage(content="", tool_calls=[{"name": "read_task_history", "args": {}, "id": "call"}])
    tool_result = ToolMessage(content="原文", tool_call_id="call")
    messages = [HumanMessage(content="任务"), first, second, HumanMessage(content="追问"), tool_call, tool_result, AIMessage(content="回答")]
    merged = merge_text_messages(messages)
    assert len(merged) == 6
    assert merged[1].content == "第一集\n\n第二集"
    assert first.content == "第一集" and second.content == "第二集"
    assert merged[3] is tool_call and merged[4] is tool_result
    reasoning = AIMessage(content="有推理协议", additional_kwargs={"reasoning_content": "内部字段"})
    assert len(merge_text_messages([first, reasoning])) == 2


def test_long_history_is_summarized_without_deleting_recent_or_original(monkeypatch, tmp_path):
    model = RecordingModel(responses=[AIMessage(content="前文摘要：主角林舟得到钥匙，尚未打开暗门。来源消息 #1。")])
    monkeypatch.setattr("melonclaw.services.task_history.build_chat_model", lambda *a, **k: model)
    now = datetime.now(UTC)
    rows = [{"id": uuid4(), "seq": index + 1, "role": "assistant", "content": "旧剧情钥匙" * 2000 if index == 0 else "最近一集：来到暗门。", "status": "completed", "display_metadata": {}, "created_at": now} for index in range(2)]
    snapshot = {"sources": [], "completed_runs": 2, "summary": "", "summary_until": 0}

    async def run():
        result = await prepare_history(snapshot, rows, SimpleNamespace(context_window=8192), settings_for(tmp_path, agent_output_reserve=512, agent_summary_keep_tokens=512, task_history_summary_max_calls=32, agent_model_call_limit=64))
        assert result["summary_until"] == 1 and "林舟" in result["summary"]
        messages = history_messages(rows, result)
        assert "最近一集" in str(messages)
        assert rows[0]["content"] == "旧剧情钥匙" * 2000
        assert snapshot["summary"] == ""
        assert model.seen

    asyncio.run(run())


def test_history_budget_handles_long_chinese_instruction_and_beijing_time_and_digest(tmp_path):
    now = datetime(2026, 10, 14, 1, 0, tzinfo=UTC)
    row_base = {
        "id": uuid4(),
        "seq": 1,
        "role": "user",
        "content": "每日追踪总结",
        "status": "completed",
        "display_metadata": {"task_setup": {"task_id": "t1"}},
        "created_at": now,
    }
    row_with_nested = {
        **row_base,
        "display_metadata": {
            "task_setup": {"task_id": "t1"},
            "task_history": {"sources": [{"id": "x", "seq": 1, "sha256": "abc"}], "summary": "nested"},
        },
    }
    # 剥离嵌套 task_history，防止 O(N^2) 哈希耦合。
    assert source_digest(row_base) == source_digest(row_with_nested)
    projected = history_messages([row_base], {"summary_until": 0})
    assert "2026-10-14T09:00:00+08:00" in projected[0].content

    async def run():
        snapshot = {"sources": [], "completed_runs": 0, "summary": "", "summary_until": 0}
        # 32K 窗口 + 10,000 中文字符要求：Token 估算下不应误报 history_context_limit。
        result = await prepare_history(
            snapshot,
            [row_base],
            SimpleNamespace(context_window=32768),
            settings_for(tmp_path),
            content="研" * 10000,
        )
        assert result["summary_until"] == 0

    asyncio.run(run())


def test_run_history_provider_hydrate_uses_lightweight_verify_and_cached_messages(monkeypatch):
    verify_calls = []

    class FakeConn:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class FakeEngine:
        def connect(self):
            return FakeConn()

    async def fake_verify(conn, user_id, snap, *, expected_digests=None):
        verify_calls.append((user_id, snap["task_id"], expected_digests))

    async def forbidden_load(*args, **kwargs):
        raise AssertionError("hydrate 不应全量调用 load_history")

    monkeypatch.setattr("melonclaw.services.task_history.verify_history_access", fake_verify)
    monkeypatch.setattr("melonclaw.services.task_history.load_history", forbidden_load)
    now = datetime(2026, 10, 14, 1, 0, tzinfo=UTC)
    rows = [{"id": uuid4(), "seq": 1, "role": "assistant", "content": "第1集", "status": "completed", "display_metadata": {}, "created_at": now}]
    snap = {"task_id": "t1", "conversation_id": str(uuid4()), "sources": [], "completed_runs": 1, "summary": "", "summary_until": 0}
    provider = RunHistoryProvider(FakeEngine(), "admin", "system", snap, rows)
    ctx = AgentContext(user_id="admin", tenant_id="system", tenant_name="系统")

    async def run():
        first = await provider.hydrate(ctx, "")
        second = await provider.hydrate(ctx, "")
        assert first["history_messages"] == second["history_messages"]
        assert len(verify_calls) == 2

    asyncio.run(run())


def test_request_projection_keeps_current_skill_and_tool_chain():
    user = HumanMessage(content="解释第二集", id="current")
    call = AIMessage(content="", tool_calls=[{"name": "read_task_history", "args": {}, "id": "read"}])
    result = ToolMessage(content="第二集原文", tool_call_id="read")
    selected_skill = SystemMessage(content="本轮选定的写作技能")
    old_tool = AIMessage(content="", tool_calls=[{"name": "old_tool", "args": {}, "id": "old"}])
    original = [HumanMessage(content="旧问题", id="old"), old_tool, selected_skill, user, call, result]

    async def run():
        async def hydrate(*args):
            return {"history_messages": [HumanMessage(content="创作要求"), AIMessage(content="第一集"), AIMessage(content="第二集")], "completed_runs": 2}
        request = SimpleNamespace(runtime=SimpleNamespace(context=SimpleNamespace(user_message_id="current")), messages=original)
        request.override = lambda **kwargs: SimpleNamespace(**kwargs)
        captured = []
        async def handler(value):
            captured.extend(value.messages)
        await TaskContextMiddleware(SimpleNamespace(hydrate=hydrate)).awrap_model_call(request, handler)
        assert selected_skill in captured
        assert captured[-3:] == [user, call, result]
        assert old_tool not in captured
        assert len([message for message in captured if isinstance(message, AIMessage) and not message.tool_calls]) == 1
        assert original[1] is old_tool and original[-1] is result

    asyncio.run(run())
