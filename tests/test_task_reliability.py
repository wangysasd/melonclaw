"""任务摘要、调度异常恢复与工具缓存回归。"""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from test_task_agent import settings_for

from melonclaw.core.task_errors import TaskError
from melonclaw.core.task_policy import TaskExecutionError, TaskRunControl
from melonclaw.services.task_history import prepare_history, summary_chunks
from melonclaw.services.task_scheduler import TaskScheduler
from melonclaw.services.tasks import TaskService


def definition(**overrides):
    return (
        dict(
            name="测试任务",
            instruction="输出简单文字",
            model_id="offline",
            schedule={"kind": "manual"},
        )
        | overrides
    )


def history_rows():
    # 超过 context_window=8192 一半预算（4096 tokens），且待摘要首段超过 2 个 UTF-8 切块。
    return [{"id": uuid4(), "seq": i + 1, "role": "assistant", "content": content,
             "status": "completed", "display_metadata": {}, "created_at": datetime.now(UTC)}
            for i, content in enumerate(["旧" * 6000, "新" * 3000])]


def snapshot():
    return {"sources": [], "completed_runs": 2, "summary": "", "summary_until": 0}


class SummaryModel:
    def __init__(self, *, hang=False):
        self.started = asyncio.Event()
        self.calls = 0
        self.hang = hang
        self.stopped = False

    def with_config(self, **kwargs):
        return self

    async def ainvoke(self, messages, config=None):
        self.calls += 1
        self.started.set()
        try:
            if self.hang:
                await asyncio.Future()
            return AIMessage(content="旧历史摘要")
        finally:
            self.stopped = True


def test_utf8_chunks_preserve_exact_text_and_preflight_the_call_limit():
    original = "中🙂文abc\n" * 200
    chunks = summary_chunks(original, 128, 40)
    assert "".join(chunks) == original
    assert all(len(chunk.encode()) <= 128 for chunk in chunks)
    with pytest.raises(TaskError, match="调用预算"):
        summary_chunks(original, 128, 1)


def test_summary_limit_fails_before_any_paid_call(monkeypatch, tmp_path):
    model = SummaryModel()
    monkeypatch.setattr("melonclaw.services.task_history.build_chat_model", lambda *a, **k: model)
    settings = settings_for(tmp_path, task_history_summary_max_calls=1, agent_output_reserve=512, agent_summary_keep_tokens=512)
    with pytest.raises(TaskError) as caught:
        asyncio.run(prepare_history(snapshot(), history_rows(), SimpleNamespace(context_window=8192), settings))
    assert caught.value.error_code == "history_summary_limit"
    assert model.calls == 0


def test_summary_timeout_and_cancellation_stop_inflight_call(monkeypatch, tmp_path):
    async def run():
        for cancel in [False, True]:
            model = SummaryModel(hang=True)
            monkeypatch.setattr("melonclaw.services.task_history.build_chat_model", lambda *a, **k: model)
            settings = settings_for(tmp_path, task_history_timeout_seconds=1, agent_output_reserve=512, agent_summary_keep_tokens=512)
            job = asyncio.create_task(prepare_history(snapshot(), history_rows(), SimpleNamespace(context_window=8192), settings))
            await asyncio.wait_for(model.started.wait(), 2)
            if cancel:
                job.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await job
            else:
                with pytest.raises(TaskError) as caught:
                    await job
                assert caught.value.error_code == "history_summary_timeout"
            assert model.calls == 1 and model.stopped
    asyncio.run(run())


def test_summary_consumes_shared_background_budget(monkeypatch, tmp_path):
    model = SummaryModel()
    monkeypatch.setattr("melonclaw.services.task_history.build_chat_model", lambda *a, **k: model)
    with pytest.raises(TaskExecutionError) as caught:
        asyncio.run(prepare_history(snapshot(), history_rows(), SimpleNamespace(context_window=8192),
                                    settings_for(tmp_path, agent_output_reserve=512, agent_summary_keep_tokens=512, task_history_summary_max_calls=8), control=TaskRunControl(2, 1)))
    assert caught.value.code == "model_limit" and model.calls == 2


def test_summary_oversized_response_retries_compression(monkeypatch, tmp_path):
    class RetrySummaryModel:
        def __init__(self):
            self.calls = 0

        def with_config(self, **kwargs):
            return self

        async def ainvoke(self, messages, config=None):
            self.calls += 1
            if self.calls == 1:
                return AIMessage(content="冗" * 4000)
            return AIMessage(content="精简摘要：保留进度与来源消息 #1。")

    model = RetrySummaryModel()
    monkeypatch.setattr("melonclaw.services.task_history.build_chat_model", lambda *a, **k: model)
    rows = [{"id": uuid4(), "seq": i + 1, "role": "assistant", "content": content,
             "status": "completed", "display_metadata": {}, "created_at": datetime.now(UTC)}
            for i, content in enumerate(["旧" * 2400, "旧二" * 1200, "新" * 4500])]
    # 总量 > 4096 tokens，recent 保留最后一条，prefix 压缩后首次输出超 summary_cap 自动重试一次。
    result = asyncio.run(prepare_history(
        snapshot(),
        rows,
        SimpleNamespace(context_window=8192),
        settings_for(tmp_path, agent_output_reserve=512, agent_summary_keep_tokens=512, task_history_summary_max_calls=4),
    ))
    assert model.calls >= 2
    assert "精简摘要" in result["summary"]

    # 多分块场景：压缩重试不得吃掉后续分块或正式回答的预留调用预算。
    class AlwaysOversizedOnChunk2:
        def __init__(self):
            self.calls = 0

        def with_config(self, **kwargs):
            return self

        async def ainvoke(self, messages, config=None):
            self.calls += 1
            if self.calls == 1:
                return AIMessage(content="冗" * 4000)  # chunk 1 首次超限 -> 允许重试（占第 2 次）
            if self.calls == 2:
                return AIMessage(content="块1精简摘要")
            if self.calls == 3:
                return AIMessage(content="冗" * 4000)  # chunk 2 超限，剩余 chunk 3 需留 1 次，不能再重试
            return AIMessage(content="块3摘要")

    strict_model = AlwaysOversizedOnChunk2()
    monkeypatch.setattr("melonclaw.services.task_history.build_chat_model", lambda *a, **k: strict_model)
    control = TaskRunControl(model_limit=5, tool_limit=5)
    with pytest.raises(TaskError) as caught:
        asyncio.run(prepare_history(
            snapshot(),
            history_rows(),  # 3 chunks
            SimpleNamespace(context_window=8192),
            settings_for(tmp_path, agent_output_reserve=512, agent_summary_keep_tokens=512, task_history_summary_max_calls=4),
            control=control,
        ))
    assert caught.value.error_code == "history_summary_invalid"
    assert strict_model.calls == 3  # 没有超过 max_calls=4，且为正式回答保留预算
    assert control.remaining("model") >= 2


def test_dispatch_due_isolates_many_bad_tasks_without_starving_and_applies_cooldown(tmp_path):
    from contextlib import asynccontextmanager

    bad_ids = [uuid4() for _ in range(110)]
    good_id = uuid4()
    enqueued = []
    advanced = []
    due_queries = 0

    class FakeTx:
        async def enqueue(self, task, snapshot, *, scheduled_for=None):
            enqueued.append(task["id"])

        async def advance_schedule(self, task_id, next_at):
            advanced.append(task_id)

    class FakeRepo:
        def __init__(self):
            self.items = [
                {"id": bid, "version": 1, "definition": {"invalid": True}, "next_run_at": datetime.now(UTC)}
                for bid in bad_ids
            ] + [
                {"id": good_id, "version": 1, "definition": definition(schedule={"kind": "daily", "local_time": "09:00"}), "next_run_at": datetime.now(UTC)},
            ]

        @asynccontextmanager
        async def due(self, *, at=None, exclude_ids=()):
            nonlocal due_queries
            due_queries += 1
            for item in self.items:
                if item["id"] not in exclude_ids and item["id"] not in advanced:
                    yield FakeTx(), item, datetime.now(UTC), False
                    return
            yield None

    service = TaskService(settings_for(tmp_path), SimpleNamespace(engine=None))
    service.repository = FakeRepo()
    # 110 条连续坏任务不会耗尽 limit=100 的分发配额，排在后面的健康任务本轮即成功分发。
    dispatched = asyncio.run(service.dispatch_due(limit=100))
    assert dispatched == 1
    assert enqueued == [good_id]
    assert advanced == [good_id]
    # 下一轮扫描：110 条坏任务都在冷却期内，SQL 侧直接排除，只需 1 次 due() 查询即发现无到期任务。
    before_second = due_queries
    assert asyncio.run(service.dispatch_due(limit=100)) == 0
    assert due_queries - before_second == 1


def test_cleanup_failure_backoff_and_close_cancels_inflight_cleanup(tmp_path):
    async def run():
        scheduler = TaskScheduler(
            settings_for(tmp_path, task_cleanup_interval_seconds=3600),
            SimpleNamespace(engine=None),
            InMemorySaver(),
        )

        async def boom(checkpointer):
            raise RuntimeError("transient")

        scheduler.service.cleanup_checkpoints = boom
        before = asyncio.get_running_loop().time()
        await scheduler._run_cleanup()
        delay = scheduler.next_cleanup - before
        assert 0 < delay <= 65

        # 清理进行中触发停服 close() 时，能干净取消并等待后台清理任务退出。
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def slow_cleanup(checkpointer):
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        scheduler.service.cleanup_checkpoints = slow_cleanup
        scheduler._cleanup_task = asyncio.create_task(scheduler._run_cleanup())
        await asyncio.wait_for(started.wait(), 2)
        await scheduler.close()
        assert cancelled.is_set()
        assert scheduler._cleanup_task is None

    asyncio.run(run())


def test_mcp_tool_cache_rekeys_on_background_config_change():
    from langchain_core.tools import tool

    from melonclaw.services.mcp_tool_cache import McpToolCache
    from melonclaw.tool.tools import McpDiscoveryResult

    calls = []

    async def fake_discover(servers, allowlists):
        calls.append((servers, allowlists))
        name = next(iter(servers))
        token = servers[name]["headers"]["Authorization"]

        @tool(f"mcp__{name}__ping")
        def ping() -> str:
            """ping"""
            return token

        ping.metadata = {"mcp": True, "mcp_server": name}
        return McpDiscoveryResult(tools=(ping,), catalog={name: (ping.name,)})

    async def run():
        cache = McpToolCache(discover=fake_discover)
        cfg1 = {"demo": {"transport": "streamable_http", "url": "https://a.invalid/mcp", "headers": {"Authorization": "Bearer v1"}}}
        cfg2 = {"demo": {"transport": "streamable_http", "url": "https://a.invalid/mcp", "headers": {"Authorization": "Bearer v2"}}}
        r1 = await cache.get_or_discover(cfg1, {"demo": ("ping",)})
        r1_hit = await cache.get_or_discover(cfg1, {"demo": ("ping",)})
        r2 = await cache.get_or_discover(cfg2, {"demo": ("ping",)})
        assert r1 is r1_hit
        assert r2 is not r1
        assert len(calls) == 2

    asyncio.run(run())
