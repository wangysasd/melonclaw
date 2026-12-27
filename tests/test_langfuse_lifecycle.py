"""跨轮恢复、并发、SDK 生命周期与真实任务调度的监控回归。"""

import asyncio
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import langfuse
import pytest
from deepagents import create_deep_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from test_langfuse_tracing import run_args, spans_after_flush
from test_langfuse_tracing import telemetry as telemetry  # noqa: F401
from test_task_agent import Model

from melonclaw.core.config import Settings
from melonclaw.core.tracing import Tracing, trace_config
from melonclaw.services.tracing import trace_chat_execution


def execution(**overrides):
    values = dict(replay_message=None, user_id="u", tenant_id="t", conversation_id=uuid4(),
                  run_id=str(uuid4()), content="question", resuming=False, project_id=None,
                  model=SimpleNamespace(profile_id="test"), request_id="r", assistant_message_id=uuid4())
    return SimpleNamespace(**(values | overrides))


@pytest.mark.parametrize("feature", ["chat-turn", "task-run"])
def test_switch_off_runs_actual_model_without_client_or_callbacks(monkeypatch, tmp_path, feature):
    monkeypatch.setattr(langfuse, "Langfuse", lambda **kw: pytest.fail("client initialized when disabled"))
    tracing = Tracing(Settings(workspace_root=tmp_path, langfuse_enabled=False))

    async def execute():
        with tracing.run(**(run_args() | {"feature": feature})):
            model = FakeMessagesListChatModel(responses=[AIMessage(content="working")])
            assert not trace_config().get("callbacks")
            assert (await model.ainvoke("hello", config=trace_config())).content == "working"
        await tracing.close()
        await tracing.close()

    asyncio.run(execute())


@pytest.mark.parametrize("url", ["", "broken", "https://[", "https://user:password@host.test", "https://host.test/?key=unsafe"])
def test_invalid_monitoring_address_does_not_block_business(monkeypatch, tmp_path, url):
    monkeypatch.setattr(langfuse, "Langfuse", lambda **kw: pytest.fail("invalid address used"))
    settings = Settings(workspace_root=tmp_path, langfuse_enabled=True, langfuse_public_key="test-public",
                        langfuse_secret_key="test-secret", langfuse_base_url=url)
    tracing = Tracing(settings)
    with tracing.run(**run_args()):
        assert not trace_config().get("callbacks")
    asyncio.run(tracing.close())


def test_replay_does_not_duplicate_trace_and_interruption_has_terminal_state(telemetry):
    tracing, _ = telemetry

    async def events(kind):
        yield {"type": kind, "content": "cached answer"}

    async def execute():
        replay = execution(replay_message={"content": "cached answer"})
        result = [event async for event in trace_chat_execution(SimpleNamespace(tracing=tracing), replay, events("completed"))]
        assert result == [{"type": "completed", "content": "cached answer"}]
        assert not spans_after_flush(telemetry)
        for kind in ("approval", "user_input_required"):
            current = execution()
            result = [event async for event in trace_chat_execution(SimpleNamespace(tracing=tracing), current, events(kind))]
            assert result[0]["type"] == kind
        assert not trace_config().get("callbacks")

    asyncio.run(execute())
    roots = spans_after_flush(telemetry)
    assert len(roots) == 2
    assert all(span.attributes["langfuse.observation.status_message"] == "interrupted" for span in roots)


def test_concurrent_model_calls_keep_tenant_session_and_parent_separate(telemetry):
    tracing, _ = telemetry
    records = []

    async def execute(index):
        tenant, user, conversation = f"tenant-{index % 4}", f"user-{index}", f"conversation-{index}"
        run_id = str(uuid4())
        args = run_args() | dict(tenant_id=tenant, user_id=user, conversation_id=conversation, run_id=run_id)
        config = {"configurable": {"thread_id": conversation}, "metadata": {"ls_model_name": "fixture-model"}}
        with tracing.run(**args) as trace:
            await asyncio.sleep(0)
            model = FakeMessagesListChatModel(responses=[AIMessage(content=f"answer-{index}")])
            result = await model.ainvoke([HumanMessage(content=f"question-{index}")], config=trace_config(config))
            trace.finish(output=result.content)
            records.append((tracing.client.create_trace_id(seed=run_id), f"{tenant}:{user}", f"{tenant}:{conversation}"))
        assert not trace_config().get("callbacks")
        assert "callbacks" not in config and config["metadata"] == {"ls_model_name": "fixture-model"}

    async def parallel():
        await asyncio.gather(*(execute(index) for index in range(20)))

    asyncio.run(parallel())
    spans = spans_after_flush(telemetry)
    assert len(spans) == 40
    expected = {int(trace_id, 16): (user, session) for trace_id, user, session in records}
    for span in spans:
        user, session = expected[span.context.trace_id]
        assert span.attributes["user.id"] == user
        assert span.attributes["session.id"] == session
    roots = {span.context.trace_id: span for span in spans if span.name == "melonclaw-chat-turn"}
    for span in spans:
        if span.attributes.get("langfuse.observation.type") == "generation":
            assert span.parent.span_id == roots[span.context.trace_id].context.span_id


def test_actual_approval_resume_stays_in_session_with_two_distinct_traces(telemetry):
    tracing, _ = telemetry
    calls = []

    @tool
    def approval_probe(value: str) -> str:
        """A controlled approval action that only appends to a test list."""
        calls.append(value)
        return "approved result"

    model = Model(responses=[
        AIMessage(content="", tool_calls=[{"name": "approval_probe", "args": {"value": "test"}, "id": "approval-call"}]),
        AIMessage(content="finished"),
    ])
    agent = create_deep_agent(model=model, tools=[approval_probe], interrupt_on={"approval_probe": True},
                              checkpointer=InMemorySaver(), name="test-approval-agent")
    config = {"configurable": {"thread_id": str(uuid4())}, "metadata": {"ls_model_name": "fixture-model"}}
    args = run_args()

    async def execute():
        with tracing.run(**args) as trace:
            pending = await agent.ainvoke({"messages": [HumanMessage(content="run controlled approval")]}, trace_config(config))
            assert pending.get("__interrupt__") and calls == []
            trace.finish(status="interrupted")
        with tracing.run(**(args | {"run_id": str(uuid4()), "input": {"resuming": True}})) as trace:
            result = await agent.ainvoke(Command(resume={"decisions": [{"type": "approve"}]}), trace_config(config))
            assert result["messages"][-1].content == "finished" and calls == ["test"]
            trace.finish(output="finished")
        assert not trace_config().get("callbacks")

    asyncio.run(execute())
    spans = spans_after_flush(telemetry)
    roots = [span for span in spans if span.name == "melonclaw-chat-turn"]
    assert len(roots) == 2 and len({span.context.trace_id for span in roots}) == 2
    assert len({span.attributes["session.id"] for span in spans}) == 1
    assert {span.attributes["langfuse.observation.status_message"] for span in roots} == {"completed", "interrupted"}


def test_root_update_and_teardown_failure_preserve_business_result(telemetry, monkeypatch):
    tracing, _ = telemetry
    real_start = tracing.client.start_as_current_observation

    @contextmanager
    def broken_teardown(**kwargs):
        with real_start(**kwargs) as span:
            monkeypatch.setattr(span, "update", lambda **kw: (_ for _ in ()).throw(RuntimeError("sdk update failure")))
            yield span
        raise RuntimeError("sdk teardown failure")

    monkeypatch.setattr(tracing.client, "start_as_current_observation", broken_teardown)
    with tracing.run(**run_args()) as trace:
        trace.finish(output="business answer")
    with pytest.raises(ValueError, match="original business failure"):
        with tracing.run(**run_args()):
            raise ValueError("original business failure")
    assert not trace_config().get("callbacks")


@pytest.mark.parametrize("name", ["langfuse.internal", "opentelemetry.exporter.otlp.proto.http.trace_exporter.internal", "opentelemetry.sdk._shared_internal.batch"])
def test_descendant_sdk_logs_are_sanitized_before_any_handler(telemetry, caplog, name):
    import logging

    private = "synthetic-private-log-secret"
    caplog.set_level(logging.WARNING)
    logging.getLogger(name).warning("body=%s", private, exc_info=RuntimeError(private))
    assert private not in caplog.text
    assert "Langfuse telemetry diagnostic" in caplog.text
