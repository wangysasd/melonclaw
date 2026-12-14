"""真实图验证任务预算、审批恢复、工具批次与重试的安全边界。"""

import asyncio
from pathlib import Path

import httpx
import openai
import pytest
from deepagents import create_deep_agent
from deepagents.backends import StateBackend
from langchain.agents import create_agent
from langchain.agents.middleware import ModelRetryMiddleware
from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain.agents.middleware.tool_call_limit import ToolCallLimitExceededError
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from melonclaw.agent.controls import build_agent_controls
from melonclaw.agent.profile import CHAT_CHILD
from melonclaw.core.agent_errors import execution_error_code, retry_transient_model_error
from melonclaw.core.chat_model import ModelInvocationError
from melonclaw.core.config import Settings, load_settings


class Model(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def _registered_tools(agent) -> set[str]:
    if 'tools' not in agent.nodes:
        return set()
    return set(agent.nodes['tools'].bound.tools_by_name)


def controls(**kwargs):
    settings = Settings(workspace_root=Path('/tmp'), agent_usage_enabled=False, **kwargs)
    return build_agent_controls(Model(responses=[AIMessage(content='summary')]), StateBackend(), settings)


def test_task_limit_survives_resume_and_new_message_resets():
    async def run():
        @tool
        def read_data() -> str:
            """Read test data."""
            return 'ok'
        model = Model(responses=[
            AIMessage(content='', tool_calls=[{'name': 'read_data', 'args': {}, 'id': 'read'}]),
            AIMessage(content='answer'),
        ])
        agent = create_agent(model, tools=[read_data], middleware=controls(agent_model_call_limit=1),
                             checkpointer=InMemorySaver(), interrupt_before=['tools'])
        cfg = {'configurable': {'thread_id': 'test'}, 'recursion_limit': 100}
        await agent.ainvoke({'messages': [HumanMessage(content='read', id='u1')]}, cfg)
        state = (await agent.aget_state(cfg)).values
        assert state['thread_model_call_count'] == 1
        with pytest.raises(ModelCallLimitExceededError):
            await agent.ainvoke(None, cfg)
        result = await agent.ainvoke({'messages': [HumanMessage(content='new', id='u2')]}, cfg)
        assert result['messages'][-1].content == 'answer'
        state = (await agent.aget_state(cfg)).values
        assert state['budget_task_id'] == 'u2' and state['thread_model_call_count'] == 1
    asyncio.run(run())


def test_overflowing_parallel_tool_batch_executes_nothing():
    async def run():
        executed = []
        @tool
        def read_data() -> str:
            """Read test data."""
            executed.append('read')
            return 'ok'
        model = Model(responses=[AIMessage(content='', tool_calls=[
            {'name': 'read_data', 'args': {}, 'id': f'read{i}'} for i in range(2)])])
        agent = create_agent(model, tools=[read_data], middleware=controls(agent_tool_call_limit=1))
        with pytest.raises(ToolCallLimitExceededError) as caught:
            await agent.ainvoke({'messages': [HumanMessage(content='read', id='u')]})
        assert executed == []
        assert execution_error_code(caught.value) == 'agent_call_limit_exceeded'
    asyncio.run(run())


def test_transient_retries_are_bounded_and_partial_output_is_not_retried():
    async def run():
        attempts = []
        cause = openai.APIConnectionError(request=httpx.Request('POST', 'https://offline.invalid'))
        class Failing(Model):
            async def _agenerate(self, messages, **kwargs):
                attempts.append(1)
                if len(attempts) < 3:
                    raise ModelInvocationError('safe') from cause
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content='ok'))])
        agent = create_agent(Failing(responses=[]), middleware=[ModelRetryMiddleware(
            max_retries=2, initial_delay=0, max_delay=0, retry_on=retry_transient_model_error, on_failure='error')])
        result = await agent.ainvoke({'messages': [HumanMessage(content='hello')]})
        assert result['messages'][-1].content == 'ok' and len(attempts) == 3
        partial = ModelInvocationError('safe', partial_output=True)
        partial.__cause__ = cause
        assert not retry_transient_model_error(partial)
        assert not retry_transient_model_error(ValueError('bad input'))
        for code in (400, 401, 403, 404, 429, 500, 502, 503, 504):
            error = openai.APIStatusError('safe', response=httpx.Response(code, request=cause.request), body=None)
            assert retry_transient_model_error(error) == (code in {429, 500, 502, 503, 504})
    asyncio.run(run())


def test_configuration_validates_relations_and_flags(monkeypatch, tmp_path):
    monkeypatch.setenv('MELONCLAW_WORKSPACE_DIR', str(tmp_path))
    monkeypatch.setenv('MELONCLAW_AGENT_OUTPUT_RESERVE', '4096')
    monkeypatch.setenv('MELONCLAW_AGENT_SUMMARY_TRIGGER_RATIO', '0.8')
    settings = load_settings()
    assert settings.summary_trigger_tokens(1_000_000) == 800_000
    monkeypatch.setenv('MELONCLAW_AGENT_TODO_ENABLED', 'false')
    assert not load_settings().agent_todo_enabled
    monkeypatch.setenv('MELONCLAW_AGENT_SUMMARY_KEEP_TOKENS', '30000')
    with pytest.raises(ValueError, match='保留'):
        load_settings().summary_trigger_tokens(32768)


def test_real_v3_stream_retries_failure_before_first_fragment(monkeypatch):
    from langchain_core.messages import AIMessageChunk
    from langchain_core.outputs import ChatGenerationChunk
    from langchain_openai import ChatOpenAI

    from melonclaw.core.chat_model import ProviderChatOpenAI
    from melonclaw.output.events import iter_research_events

    async def run():
        attempts = []
        async def stream(self, *args, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                raise openai.APIConnectionError(request=httpx.Request('POST', 'https://offline.invalid'))
            yield ChatGenerationChunk(message=AIMessageChunk(content='success'))
        monkeypatch.setattr(ChatOpenAI, '_astream', stream)
        model = ProviderChatOpenAI(model='offline', api_key='offline-placeholder', max_retries=0)
        agent = create_agent(model, middleware=controls(agent_retry_initial_delay=0, agent_retry_max_delay=0))
        events = [e async for e in iter_research_events(agent, {'messages': [HumanMessage(content='hi', id='u')]}, {}, usage_enabled=True)]
        assert len(attempts) == 2
        assert 'success' in ''.join(e.get('delta', '') for e in events)
        assert {e['status'] for e in events if e['type'] == 'model_usage'} >= {'completed', 'failed'}
    asyncio.run(run())


def test_context_overflow_triggers_summary_fallback_without_transient_retry():
    from langchain_core.exceptions import ContextOverflowError

    async def run():
        seen = []
        class Overflow(Model):
            async def _agenerate(self, messages, **kwargs):
                seen.append(list(messages))
                if len(seen) == 1:
                    raise ContextOverflowError('too long')
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content='done'))])
        agent = create_deep_agent(model=Overflow(responses=[]), middleware=controls(agent_summary_keep_tokens=128))
        messages = [HumanMessage(content='past ' * 120, id=f'u{i}') for i in range(12)]
        messages.append(HumanMessage(content='current question', id='current'))
        result = await agent.ainvoke({'messages': messages})
        assert result['messages'][-1].content == 'done'
        assert len(seen) == 2
        assert len(seen[-1]) < len(seen[0])
        assert seen[-1][-1].content == 'current question'
    asyncio.run(run())


def test_official_todo_is_optional_and_updates_graph_state():
    from melonclaw.agent.controls import TODO_TOOL_DESCRIPTION

    async def run():
        enabled = controls()
        todo_tools = [tool for mw in enabled for tool in getattr(mw, 'tools', ()) if tool.name == 'write_todos']
        assert len(todo_tools) == 1
        assert todo_tools[0].description == TODO_TOOL_DESCRIPTION
        assert 'When to Use This Tool' not in todo_tools[0].description
        model = Model(responses=[AIMessage(content='', tool_calls=[{
            'name': 'write_todos', 'args': {'todos': [{'content': 'Read data', 'status': 'in_progress'}]}, 'id': 'todo'}]),
            AIMessage(content='ready')])
        agent = create_agent(model, middleware=enabled)
        result = await agent.ainvoke({'messages': [HumanMessage(content='plan', id='u')]})
        assert result['todos'] == [{'content': 'Read data', 'status': 'in_progress'}]
        disabled = controls(agent_todo_enabled=False)
        disabled_agent = create_agent(Model(responses=[AIMessage(content='ready')]), middleware=disabled)
        assert _registered_tools(disabled_agent) == set()
    asyncio.run(run())


def test_different_model_windows_compute_independent_thresholds():
    settings = Settings(workspace_root=Path('/tmp'))
    assert settings.summary_trigger_tokens(1_000_000) == 800_000
    assert settings.summary_trigger_tokens(128_000) == 102_400
    assert settings.summary_trigger_tokens(32_768) == 26_214
    assert settings.context_editing_trigger_tokens(1_000_000) == 550_000
    assert settings.context_editing_trigger_tokens(128_000) == 70_400
    with pytest.raises(ValueError, match='输出预留'):
        settings.summary_trigger_tokens(4096)
    with pytest.raises(ValueError, match='保留'):
        Settings(workspace_root=Path('/tmp'), agent_summary_keep_tokens=900_000).summary_trigger_tokens(1_000_000)
    with pytest.raises(ValueError, match='清理触发比例'):
        Settings(
            workspace_root=Path('/tmp'),
            agent_context_editing_trigger_ratio=0.8,
            agent_summary_trigger_ratio=0.8,
        )
    with pytest.raises(ValueError, match='负数'):
        Settings(workspace_root=Path('/tmp'), agent_context_editing_keep=-1)


def test_context_editing_clears_old_tool_outputs_before_summary_and_keeps_checkpoint():
    async def run():
        seen = []

        class RecordingModel(Model):
            async def _agenerate(self, messages, **kwargs):
                seen.append(list(messages))
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content='ok'))])

        settings = Settings(
            workspace_root=Path('/tmp'),
            agent_usage_enabled=False,
            agent_todo_enabled=False,
            agent_output_reserve=512,
            agent_summary_trigger_ratio=0.8,
            agent_summary_keep_tokens=200,
            agent_context_editing_enabled=True,
            agent_context_editing_trigger_ratio=0.1,
            agent_context_editing_keep=1,
        )
        model = RecordingModel(responses=[])
        mw = build_agent_controls(model, StateBackend(), settings, context_window=10_000)
        saver = InMemorySaver()
        agent = create_deep_agent(model=model, middleware=mw, checkpointer=saver)
        cfg = {'configurable': {'thread_id': 'ctx-edit'}}
        old_payload = 'old-web-content ' * 400
        recent_payload = 'recent-web-content ' * 40
        messages = [
            HumanMessage(content='start', id='u1'),
            AIMessage(content='', tool_calls=[{'name': 'find_tools', 'args': {}, 'id': 't_find'}]),
            ToolMessage(content='loaded: web_fetch', tool_call_id='t_find', name='find_tools'),
            AIMessage(content='', tool_calls=[{'name': 'web_fetch', 'args': {}, 'id': 't_old'}]),
            ToolMessage(content=old_payload, tool_call_id='t_old', name='web_fetch'),
            AIMessage(content='', tool_calls=[{'name': 'web_fetch', 'args': {}, 'id': 't_recent'}]),
            ToolMessage(content=recent_payload, tool_call_id='t_recent', name='web_fetch'),
            HumanMessage(content='continue', id='u2'),
        ]
        result = await agent.ainvoke({'messages': messages}, cfg)
        assert result['messages'][-1].content == 'ok'
        assert len(seen) == 1
        outbound_tools = {m.tool_call_id: m.content for m in seen[0] if isinstance(m, ToolMessage)}
        assert outbound_tools['t_find'] == 'loaded: web_fetch'
        assert outbound_tools['t_old'] == '[cleared]'
        assert outbound_tools['t_recent'] == recent_payload
        saved_tools = {
            m.tool_call_id: m.content
            for m in (await agent.aget_state(cfg)).values['messages']
            if isinstance(m, ToolMessage)
        }
        assert saved_tools['t_old'] == old_payload

    asyncio.run(run())


def test_compact_tool_respects_scope_flag_and_executes():
    from melonclaw.core.interpreter import INTERPRETER_PTC_TOOLS

    assert 'compact_conversation' not in INTERPRETER_PTC_TOOLS

    async def run():
        settings = Settings(
            workspace_root=Path('/tmp'),
            agent_usage_enabled=False,
            agent_todo_enabled=False,
            agent_compact_tool_enabled=True,
        )
        default_mw = build_agent_controls(
            Model(responses=[AIMessage(content='ok')]), StateBackend(), settings,
        )
        default_agent = create_agent(Model(responses=[AIMessage(content='ok')]), middleware=default_mw)
        assert 'compact_conversation' not in _registered_tools(default_agent)

        disabled_settings = Settings(
            workspace_root=Path('/tmp'),
            agent_usage_enabled=False,
            agent_todo_enabled=False,
            agent_compact_tool_enabled=False,
        )
        disabled_mw = build_agent_controls(
            Model(responses=[AIMessage(content='ok')]),
            StateBackend(),
            disabled_settings,
            allow_compact_tool=True,
        )
        disabled_agent = create_agent(Model(responses=[AIMessage(content='ok')]), middleware=disabled_mw)
        assert 'compact_conversation' not in _registered_tools(disabled_agent)

        model = Model(responses=[
            AIMessage(content='', tool_calls=[{'name': 'compact_conversation', 'args': {}, 'id': 'c1'}]),
            AIMessage(content='compacted'),
        ])
        enabled_mw = build_agent_controls(
            model, StateBackend(), settings, allow_compact_tool=True,
        )
        agent = create_agent(model, middleware=enabled_mw)
        result = await agent.ainvoke({'messages': [HumanMessage(content='compact now', id='u1')]})
        assert result['messages'][-1].content == 'compacted'
        tool_messages = [m for m in result['messages'] if isinstance(m, ToolMessage)]
        assert len(tool_messages) == 1 and tool_messages[0].name == 'compact_conversation'

    asyncio.run(run())


def test_tool_retry_recovers_transient_error_on_allowlisted_read_only_tool():
    from melonclaw.core.agent_errors import TransientToolError

    async def run():
        attempts = []

        @tool("internet_search")
        def internet_search(query: str) -> str:
            """Simulated web search."""
            attempts.append(query)
            if len(attempts) < 3:
                raise TransientToolError("网页搜索触发频率限制（QPS 超限），请稍后重试。")
            return f"results for {query}"

        model = Model(responses=[
            AIMessage(content='', tool_calls=[{'name': 'internet_search', 'args': {'query': 'melon'}, 'id': 's1'}]),
            AIMessage(content='found'),
        ])
        mw = controls(
            agent_todo_enabled=False,
            agent_tool_retry_max_retries=2,
            agent_tool_retry_initial_delay=0,
            agent_tool_retry_max_delay=0,
        )
        agent = create_agent(model, tools=[internet_search], middleware=mw)
        result = await agent.ainvoke({'messages': [HumanMessage(content='search', id='u1')]})
        assert result['messages'][-1].content == 'found'
        assert len(attempts) == 3
        tool_msgs = [m for m in result['messages'] if isinstance(m, ToolMessage)]
        assert len(tool_msgs) == 1 and tool_msgs[0].content == 'results for melon'

    asyncio.run(run())


def test_tool_retry_skips_non_transient_and_non_allowlisted_tools():
    async def run():
        fetch_attempts = []
        write_attempts = []

        @tool("web_fetch")
        def web_fetch(url: str) -> str:
            """Simulated web fetch."""
            fetch_attempts.append(url)
            raise RuntimeError("无法获取该网页的可用正文内容（网页不可达、被站点策略拦截或无正文）。")

        @tool("write_record")
        def write_record(value: str) -> str:
            """Simulated mutating tool."""
            write_attempts.append(value)
            raise httpx.ConnectTimeout("timed out")

        model = Model(responses=[
            AIMessage(content='', tool_calls=[{'name': 'web_fetch', 'args': {'url': 'https://example.com'}, 'id': 'f1'}]),
            AIMessage(content='', tool_calls=[{'name': 'write_record', 'args': {'value': 'v'}, 'id': 'w1'}]),
            AIMessage(content='graceful fallback'),
        ])
        mw = controls(
            agent_todo_enabled=False,
            agent_tool_retry_max_retries=2,
            agent_tool_retry_initial_delay=0,
            agent_tool_retry_max_delay=0,
        )
        agent = create_agent(model, tools=[web_fetch, write_record], middleware=mw)
        result = await agent.ainvoke({'messages': [HumanMessage(content='run', id='u1')]})
        assert result['messages'][-1].content == 'graceful fallback'
        assert len(fetch_attempts) == 1
        assert len(write_attempts) == 1
        tool_msgs = {m.tool_call_id: m for m in result['messages'] if isinstance(m, ToolMessage)}
        assert tool_msgs['f1'].status == 'error' and '无法获取该网页' in tool_msgs['f1'].content
        assert tool_msgs['w1'].status == 'error' and '超时' in tool_msgs['w1'].content

    asyncio.run(run())


def test_tool_error_middleware_sanitizes_paths_and_propagates_hard_errors():
    from langchain_core.tools import ToolException

    from melonclaw.core.task_policy import TaskExecutionError

    with pytest.raises(ValueError, match='工具最大重试间隔'):
        Settings(workspace_root=Path('/tmp'), agent_tool_retry_initial_delay=5, agent_tool_retry_max_delay=1)

    async def run():
        @tool("leaky_tool")
        def leaky_tool() -> str:
            """Raises a ToolException containing a host path."""
            raise ToolException("failed reading /Users/alice/secret.env")

        @tool("hard_stop_tool")
        def hard_stop_tool() -> str:
            """Raises a TaskExecutionError that must propagate."""
            raise TaskExecutionError("budget_exceeded", "stop")

        mw = controls(
            agent_todo_enabled=False,
            agent_tool_retry_max_retries=0,
            agent_tool_retry_initial_delay=0,
            agent_tool_retry_max_delay=0,
        )
        agent1 = create_agent(
            Model(responses=[
                AIMessage(content='', tool_calls=[{'name': 'leaky_tool', 'args': {}, 'id': 'l1'}]),
                AIMessage(content='handled'),
            ]),
            tools=[leaky_tool],
            middleware=mw,
        )
        res1 = await agent1.ainvoke({'messages': [HumanMessage(content='leak', id='u1')]})
        assert res1['messages'][-1].content == 'handled'
        err_msg = next(m for m in res1['messages'] if isinstance(m, ToolMessage))
        assert err_msg.status == 'error'
        assert '/Users/alice' not in err_msg.content

        agent2 = create_agent(
            Model(responses=[
                AIMessage(content='', tool_calls=[{'name': 'hard_stop_tool', 'args': {}, 'id': 'h1'}]),
            ]),
            tools=[hard_stop_tool],
            middleware=mw,
        )
        with pytest.raises(TaskExecutionError):
            await agent2.ainvoke({'messages': [HumanMessage(content='stop', id='u2')]})

    asyncio.run(run())


def test_run_control_drains_real_graph_and_preserves_checkpoint():
    from langgraph.errors import GraphDrained

    from melonclaw.core.run_control import request_drain_all
    from melonclaw.output.events import iter_research_events

    async def run():
        @tool("trigger_drain")
        def trigger_drain() -> str:
            """Triggers cooperative shutdown drain during tool step."""
            assert request_drain_all("shutdown") >= 1
            return "tool finished cleanly"

        model = Model(responses=[
            AIMessage(content='', tool_calls=[{'name': 'trigger_drain', 'args': {}, 'id': 'd1'}]),
            AIMessage(content='should not run after drain'),
        ])
        saver = InMemorySaver()
        agent = create_agent(model, tools=[trigger_drain], checkpointer=saver)
        cfg = {'configurable': {'thread_id': 'drain-test'}}
        with pytest.raises(GraphDrained):
            async for _ in iter_research_events(
                agent, {'messages': [HumanMessage(content='go', id='u1')]}, cfg,
            ):
                pass
        assert request_drain_all("shutdown") == 0
        state = await agent.aget_state(cfg)
        tool_msgs = [m for m in state.values['messages'] if isinstance(m, ToolMessage)]
        assert len(tool_msgs) == 1 and tool_msgs[0].content == 'tool finished cleanly'

    asyncio.run(run())


def test_task_run_control_stop_drains_and_maps_graph_drained():
    from uuid import uuid4

    from langgraph.errors import GraphDrained

    from melonclaw.core.agent_context import AgentContext
    from melonclaw.core.task_policy import TaskRunControl
    from melonclaw.services.task_execution import execute_task_agent

    async def run():
        ctrl = TaskRunControl(model_limit=5, tool_limit=5)
        assert not ctrl.graph_control.drain_requested

        class DrainingAgent:
            async def astream(self, _input, _config, *, control=None, **_kwargs):
                assert control is ctrl.graph_control
                ctrl.stop("shutdown")
                assert ctrl.graph_control.drain_requested
                raise GraphDrained("shutdown")
                yield  # pragma: no cover

        outcome = await execute_task_agent(
            DrainingAgent(),
            run_id=uuid4(),
            instruction="check status",
            context=AgentContext(user_id="u1", tenant_id="t1", tenant_name="default"),
            control=ctrl,
            settings=Settings(workspace_root=Path('/tmp')),
        )
        assert outcome.status == "cancelled" and outcome.error_code == "cancelled"

    asyncio.run(run())


def test_tracing_configures_and_clears_trace_policy(monkeypatch):
    from langchain.agents.middleware import configure_trace_policy, omit_payload

    from melonclaw.core.tracing import Tracing

    monkeypatch.setattr("melonclaw.core.tracing.configure_langfuse_environment", lambda: None)
    policy_globals = configure_trace_policy.__globals__

    class DummyLangfuse:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def shutdown(self):
            pass

    monkeypatch.setattr("langfuse.Langfuse", DummyLangfuse)
    monkeypatch.setattr("melonclaw.core.trace_exporter.otlp_exporter", lambda _s: object())

    async def run():
        s_omit = Settings(
            workspace_root=Path('/tmp'),
            langfuse_enabled=True,
            langfuse_public_key="pk-lf-test-12345678",
            langfuse_secret_key="sk-lf-test-12345678",
            langfuse_base_url="https://langfuse.example.com",
            langfuse_capture_content=False,
        )
        t_omit = Tracing(s_omit)
        assert policy_globals["_DEFAULT_TRACE_POLICY"] is not None
        assert policy_globals["_DEFAULT_TRACE_POLICY"].process_inputs is omit_payload
        assert policy_globals["_DEFAULT_TRACE_POLICY"].process_outputs is omit_payload
        await t_omit.close()
        assert policy_globals["_DEFAULT_TRACE_POLICY"] is None

        s_redact = Settings(
            workspace_root=Path('/tmp'),
            langfuse_enabled=True,
            langfuse_public_key="pk-lf-test-12345678",
            langfuse_secret_key="sk-lf-test-12345678",
            langfuse_base_url="https://langfuse.example.com",
            langfuse_capture_content=True,
        )
        t_redact = Tracing(s_redact)
        policy = policy_globals["_DEFAULT_TRACE_POLICY"]
        assert policy is not None and policy.process_inputs is not None
        redacted = policy.process_inputs({"api_key": "sk-lf-test-12345678", "text": "ok"})
        assert redacted["api_key"] == "[REDACTED]" and redacted["text"] == "ok"
        await t_redact.close()
        assert policy_globals["_DEFAULT_TRACE_POLICY"] is None

    asyncio.run(run())


def test_per_tool_soft_limit_degrades_gracefully_and_resets_per_user_message():
    async def run():
        search_calls = []
        fetch_calls = []

        @tool("internet_search")
        def internet_search(query: str) -> str:
            """Simulated web search."""
            search_calls.append(query)
            return f"search:{query}"

        @tool("web_fetch")
        def web_fetch(url: str) -> str:
            """Simulated web fetch."""
            fetch_calls.append(url)
            return f"fetch:{url}"

        model = Model(responses=[
            AIMessage(content='', tool_calls=[{'name': 'internet_search', 'args': {'query': 'q1'}, 'id': 's1'}]),
            AIMessage(content='', tool_calls=[{'name': 'internet_search', 'args': {'query': 'q2'}, 'id': 's2'}]),
            AIMessage(content='', tool_calls=[{'name': 'internet_search', 'args': {'query': 'q3'}, 'id': 's3'}]),
            AIMessage(content='', tool_calls=[{'name': 'web_fetch', 'args': {'url': 'https://example.com'}, 'id': 'f1'}]),
            AIMessage(content='graceful wrap-up'),
            AIMessage(content='', tool_calls=[{'name': 'internet_search', 'args': {'query': 'q4'}, 'id': 's4'}]),
            AIMessage(content='new turn ok'),
        ])
        mw = controls(
            agent_todo_enabled=False,
            agent_search_tool_call_limit=2,
            agent_fetch_tool_call_limit=2,
        )
        agent = create_agent(
            model,
            tools=[internet_search, web_fetch],
            middleware=mw,
            checkpointer=InMemorySaver(),
        )
        cfg = {'configurable': {'thread_id': 'soft-limit'}}
        res1 = await agent.ainvoke({'messages': [HumanMessage(content='research', id='u1')]}, cfg)
        assert res1['messages'][-1].content == 'graceful wrap-up'
        assert search_calls == ['q1', 'q2']
        assert fetch_calls == ['https://example.com']
        tool_msgs = {m.tool_call_id: m for m in res1['messages'] if isinstance(m, ToolMessage)}
        assert tool_msgs['s1'].content == 'search:q1'
        assert tool_msgs['s2'].content == 'search:q2'
        assert tool_msgs['s3'].status == 'error'
        assert 'internet_search' in tool_msgs['s3'].content
        assert tool_msgs['f1'].content == 'fetch:https://example.com'

        res2 = await agent.ainvoke({'messages': [HumanMessage(content='next question', id='u2')]}, cfg)
        assert res2['messages'][-1].content == 'new turn ok'
        assert search_calls == ['q1', 'q2', 'q4']

    asyncio.run(run())


def test_per_tool_soft_limit_config_validation_and_scope():
    with pytest.raises(ValueError, match='单工具软限额'):
        Settings(workspace_root=Path('/tmp'), agent_search_tool_call_limit=-1)

    settings = Settings(
        workspace_root=Path('/tmp'),
        agent_usage_enabled=False,
        agent_search_tool_call_limit=0,
        agent_fetch_tool_call_limit=5,
        agent_eval_tool_call_limit=0,
        agent_task_tool_call_limit=3,
    )
    main_names = {
        mw.name
        for mw in build_agent_controls(
            Model(responses=[AIMessage(content='ok')]), StateBackend(), settings,
        )
    }
    child_names = {
        mw.name
        for mw in build_agent_controls(
            Model(responses=[AIMessage(content='ok')]), StateBackend(), settings, profile=CHAT_CHILD,
        )
    }
    assert 'ToolCallLimitMiddleware[internet_search]' not in main_names
    assert 'ToolCallLimitMiddleware[eval]' not in main_names
    assert 'ToolCallLimitMiddleware[web_fetch]' in main_names
    assert 'ToolCallLimitMiddleware[task]' in main_names
    assert 'ToolCallLimitMiddleware[web_fetch]' in child_names
    assert 'ToolCallLimitMiddleware[task]' not in child_names


def test_pii_middleware_redacts_tool_result_secrets_and_preserves_safe_data():
    import json

    async def run():
        seen_by_model = []

        class RecordingModel(Model):
            async def _agenerate(self, messages, **kwargs):
                seen_by_model.append(list(messages))
                if len(seen_by_model) == 1:
                    return ChatResult(generations=[ChatGeneration(message=AIMessage(
                        content='',
                        tool_calls=[{'name': 'read_config', 'args': {}, 'id': 'c1'}],
                    ))])
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content='done'))])

        raw_payload = json.dumps(
            {
                'api_key': 'sk-live-1234567890abcdef',
                'authorization': 'Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig',
                'header_note': 'send Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig',
                'database_url': 'postgresql+asyncpg://admin:SuperSecretPass@127.0.0.1:5432/db',
                'mcp_url': 'https://mcp.example.com/sse?token=secret_token_999&mode=live',
                'pem': '-----BEGIN RSA PRIVATE KEY-----\nabc123\n-----END RSA PRIVATE KEY-----',
                'runtime_note': 'leaked jwt custom-runtime-jwt-secret-value here',
                'safe_preview': 'sk-1****abcd',
                'safe_url': 'https://docs.example.com/report/2026',
                'safe_number': '6005191234567890',
                'placeholder': '${OPENAI_API_KEY}',
            },
            ensure_ascii=False,
        )

        @tool('read_config')
        def read_config() -> str:
            """Return simulated tool output containing secrets and safe fields."""
            return raw_payload

        settings = Settings(
            workspace_root=Path('/tmp'),
            agent_usage_enabled=False,
            agent_todo_enabled=False,
            jwt_secret='custom-runtime-jwt-secret-value',
            agent_tool_result_pii_redaction_enabled=True,
        )
        model = RecordingModel(responses=[])
        saver = InMemorySaver()
        agent = create_agent(
            model,
            tools=[read_config],
            middleware=build_agent_controls(model, StateBackend(), settings),
            checkpointer=saver,
        )
        cfg = {'configurable': {'thread_id': 'pii-redact'}}
        result = await agent.ainvoke({'messages': [HumanMessage(content='check', id='u1')]}, cfg)
        assert result['messages'][-1].content == 'done'
        assert len(seen_by_model) == 2

        outbound_tool = next(m for m in seen_by_model[1] if isinstance(m, ToolMessage))
        parsed = json.loads(outbound_tool.content)
        assert parsed['api_key'] == '[REDACTED_SECRET]'
        assert parsed['authorization'] == '[REDACTED_SECRET]'
        assert parsed['header_note'] == 'send Bearer [REDACTED_SECRET]'
        assert parsed['database_url'] == 'postgresql+asyncpg://[REDACTED_SECRET]@127.0.0.1:5432/db'
        assert parsed['mcp_url'] == 'https://mcp.example.com/sse?token=[REDACTED_SECRET]&mode=live'
        assert parsed['pem'] == '[REDACTED_SECRET]'
        assert parsed['runtime_note'] == 'leaked jwt [REDACTED_SECRET] here'
        assert parsed['safe_preview'] == 'sk-1****abcd'
        assert parsed['safe_url'] == 'https://docs.example.com/report/2026'
        assert parsed['safe_number'] == '6005191234567890'
        assert parsed['placeholder'] == '${OPENAI_API_KEY}'

        saved_tool = next(
            m for m in (await agent.aget_state(cfg)).values['messages'] if isinstance(m, ToolMessage)
        )
        assert 'sk-live-1234567890abcdef' not in saved_tool.content
        assert 'SuperSecretPass' not in saved_tool.content
        assert 'custom-runtime-jwt-secret-value' not in saved_tool.content

        # 所有历史 Checkpoint 快照中都不能出现原始凭据（脱敏发生在 wrap_tool_call 提交之前）
        history = [snapshot async for snapshot in agent.aget_state_history(cfg)]
        assert len(history) >= 2
        for snapshot in history:
            for msg in snapshot.values.get('messages', []):
                if isinstance(msg, ToolMessage) and isinstance(msg.content, str):
                    assert 'sk-live-1234567890abcdef' not in msg.content
                    assert 'SuperSecretPass' not in msg.content
                    assert 'custom-runtime-jwt-secret-value' not in msg.content
                    assert 'BEGIN RSA PRIVATE KEY' not in msg.content

        # 关闭开关时不做工具结果脱敏
        seen_disabled = []

        class RecordingDisabledModel(Model):
            async def _agenerate(self, messages, **kwargs):
                seen_disabled.append(list(messages))
                if len(seen_disabled) == 1:
                    return ChatResult(generations=[ChatGeneration(message=AIMessage(
                        content='',
                        tool_calls=[{'name': 'read_config', 'args': {}, 'id': 'c2'}],
                    ))])
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content='done'))])

        disabled_settings = Settings(
            workspace_root=Path('/tmp'),
            agent_usage_enabled=False,
            agent_todo_enabled=False,
            agent_tool_result_pii_redaction_enabled=False,
        )
        disabled_model = RecordingDisabledModel(responses=[])
        disabled_agent = create_agent(
            disabled_model,
            tools=[read_config],
            middleware=build_agent_controls(disabled_model, StateBackend(), disabled_settings),
        )
        await disabled_agent.ainvoke({'messages': [HumanMessage(content='check', id='u2')]})
        raw_outbound = next(m for m in seen_disabled[1] if isinstance(m, ToolMessage))
        assert 'sk-live-1234567890abcdef' in raw_outbound.content

    asyncio.run(run())


def test_tool_redaction_covers_v3_sse_parallel_command_and_json_metadata():
    import json

    from langgraph.types import Command

    from melonclaw.output.events import iter_research_events

    async def run():
        payload = json.dumps(
            {
                'password_min_length': 8,
                'secret_count': 3,
                'has_password': True,
                'password_expired_at': '2026-12-01',
                'nested': json.dumps({'api_key': 'sk-nested-9876543210', 'count': 2}),
                'db': 'postgresql+asyncpg://admin:SuperSecretPass@127.0.0.1:5432/db',
                'runtime_leak': 'token=custom-runtime-jwt-secret-value',
                'pem': '-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----',
            },
            ensure_ascii=False,
        )

        @tool('emit_json')
        def emit_json() -> str:
            """Return JSON containing both business metadata and real secrets."""
            return payload

        @tool('emit_cmd')
        def emit_cmd() -> Command:
            """Return a Command carrying a ToolMessage with a secret."""
            return Command(update={
                'messages': [
                    ToolMessage(
                        content='cmd secret custom-runtime-jwt-secret-value',
                        tool_call_id='p2',
                        name='emit_cmd',
                    )
                ]
            })

        model = Model(responses=[
            AIMessage(
                content='',
                tool_calls=[
                    {'name': 'emit_json', 'args': {}, 'id': 'p1'},
                    {'name': 'emit_cmd', 'args': {}, 'id': 'p2'},
                ],
            ),
            AIMessage(content='ok'),
        ])
        settings = Settings(
            workspace_root=Path('/tmp'),
            agent_usage_enabled=False,
            agent_todo_enabled=False,
            jwt_secret='custom-runtime-jwt-secret-value',
            agent_tool_result_pii_redaction_enabled=True,
        )
        saver = InMemorySaver()
        agent = create_agent(
            model,
            tools=[emit_json, emit_cmd],
            middleware=build_agent_controls(model, StateBackend(), settings),
            checkpointer=saver,
        )
        cfg = {'configurable': {'thread_id': 'v3-pii-sse'}}
        events = [
            e async for e in iter_research_events(
                agent,
                {'messages': [HumanMessage(content='go', id='u1')]},
                cfg,
            )
        ]

        # 1. 短正文流式输出不被缓冲吞掉
        assert 'ok' in ''.join(str(e.get('delta', '') or e.get('text', '')) for e in events)

        # 2. v3 工具结果 SSE 事件中不能泄露运行密钥、数据库密码或私钥
        tool_events = [e for e in events if e.get('type') == 'assistant_tool_result']
        assert len(tool_events) >= 1
        for event in tool_events:
            preview = str(event.get('result', {}).get('result_preview', ''))
            assert 'SuperSecretPass' not in preview
            assert 'custom-runtime-jwt-secret-value' not in preview
            assert 'sk-nested-9876543210' not in preview
            assert 'BEGIN PRIVATE KEY' not in preview

        # 3. 历史快照与最新状态中，合法 JSON 与业务元字段完整保留，并行 ToolMessage 与 Command 均已脱敏
        history = [snapshot async for snapshot in agent.aget_state_history(cfg)]
        for snapshot in history:
            for msg in snapshot.values.get('messages', []):
                if isinstance(msg, ToolMessage) and isinstance(msg.content, str):
                    assert 'SuperSecretPass' not in msg.content
                    assert 'custom-runtime-jwt-secret-value' not in msg.content
                    assert 'sk-nested-9876543210' not in msg.content
                    assert 'BEGIN PRIVATE KEY' not in msg.content

        latest_tools = {
            m.tool_call_id: m.content
            for m in (await agent.aget_state(cfg)).values['messages']
            if isinstance(m, ToolMessage)
        }
        parsed = json.loads(latest_tools['p1'])
        assert parsed['password_min_length'] == 8
        assert parsed['secret_count'] == 3
        assert parsed['has_password'] is True
        assert parsed['password_expired_at'] == '2026-12-01'
        nested = json.loads(parsed['nested'])
        assert nested == {'api_key': '[REDACTED_SECRET]', 'count': 2}
        assert latest_tools['p2'] == 'cmd secret [REDACTED_SECRET]'

    asyncio.run(run())


def test_tool_redaction_stays_linear_on_adversarial_backslashes_and_quotes():
    from time import perf_counter

    from melonclaw.core.tool_redaction import redact_secret_text

    assert redact_secret_text('secret="abc12345"') == 'secret="[REDACTED_SECRET]"'
    assert redact_secret_text("password='abc12345'") == "password='[REDACTED_SECRET]'"
    assert redact_secret_text('title="Spurs\' 2026-27 record"') == 'title="Spurs\' 2026-27 record"'

    adversarial = [
        'api_key="' + ('a\\' * 4000) + 'unclosed',
        'title="' + ('a\\' * 4000) + 'unclosed',
        'a' * 40_000 + ':"val"',
    ]
    started = perf_counter()
    for text in adversarial:
        redact_secret_text(text)
    assert perf_counter() - started < 0.5
