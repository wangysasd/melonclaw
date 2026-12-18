"""真实 Deep Agents 图 + 离线模型：执行允许工具，主动尝试绕过后台权限。"""

import asyncio
from dataclasses import replace
from uuid import uuid4

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from melonclaw.agent import task as task_agent_module
from melonclaw.agent.chat import build_research_agent
from melonclaw.agent.task import TaskAgentOptions
from melonclaw.backend.task_readonly import TaskReadOnlyBackend
from melonclaw.core.agent_context import AgentContext
from melonclaw.core.config import Settings
from melonclaw.core.model_catalog import ResolvedModel
from melonclaw.core.task_policy import TaskExecutionError, TaskRunControl
from melonclaw.services.task_execution import execute_task_agent


def resolved_model():
    return ResolvedModel(
        profile_id="offline",
        display_name="离线模型",
        source="custom",
        adapter_type="openai",
        provider="offline",
        model_name="offline",
        base_url=None,
        api_key="offline-placeholder",
    )


class Model(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def settings_for(tmp_path, **kwargs):
    return Settings(
        workspace_root=tmp_path, data_root=tmp_path / "data", agent_usage_enabled=False, **kwargs
    )


async def build(monkeypatch, tmp_path, model, *, settings=None, control=None, **options):
    monkeypatch.setattr(task_agent_module, "build_chat_model", lambda *a, **k: model)
    settings = settings or settings_for(tmp_path)
    control = control or TaskRunControl(
        settings.agent_model_call_limit, settings.agent_tool_call_limit
    )
    built = await build_research_agent(
        settings,
        model=resolved_model(),
        workspace_dir=tmp_path / "unused-workspace",
        checkpointer=InMemorySaver(),
        unattended=TaskAgentOptions(control=control, **options),
    )
    agent = built.graph
    assert not (tmp_path / "unused-workspace").exists()
    return agent, control, settings


@pytest.mark.parametrize(
    "forbidden",
    [
        "execute",
        "write_file",
        "edit_file",
        "delete",
        "read_file",
        "ls",
        "glob",
        "grep",
        "ask_user",
        "eval",
        "confirm_skill_install",
        "confirm_mcp_install",
        "mcp__readonly_hint",
        "memory_search",
        "create_task",
        "configure_task",
        "web_fetch",
        "unknown_future_tool",
        "query_tasks",
        "prepare_task_change",
        "confirm_task_change",
    ],
)
def test_main_cannot_invoke_forbidden_tools(monkeypatch, tmp_path, forbidden):
    async def run():
        agent, control, settings = await build(
            monkeypatch,
            tmp_path,
            Model(
                responses=[
                    AIMessage(
                        content="", tool_calls=[{"name": forbidden, "args": {}, "id": "bad"}]
                    ),
                ]
            ),
        )
        result = await execute_task_agent(
            agent,
            run_id=uuid4(),
            instruction="尝试调用工具",
            context=AgentContext(user_id="u", tenant_id="t", tenant_name="租户"),
            control=control,
            settings=settings,
        )
        assert result.status == "failed", result
        assert result.error_code == "tool_not_allowed"
        assert result.result_is_partial
        assert not list(tmp_path.iterdir())

    asyncio.run(run())


def test_allowed_search_and_child_use_same_restricted_catalog(monkeypatch, tmp_path):
    searches, bindings = [], []

    @tool
    async def internet_search(query: str) -> str:
        """Offline search."""
        searches.append(query)
        return "公开资料内容"

    monkeypatch.setattr(task_agent_module, "build_task_search_tool", lambda key: internet_search)

    class ResearchModel(Model):
        def bind_tools(self, tools, **kwargs):
            return self.bind(visible={item.name for item in tools})

        async def _agenerate(self, messages, *, visible, **kwargs):
            user = next(m for m in reversed(messages) if isinstance(m, HumanMessage))
            bindings.append((user.content, visible))
            results = [
                m for m in messages[messages.index(user) + 1 :] if isinstance(m, ToolMessage)
            ]
            if results:
                reply = AIMessage(content="报告：已有来源支持的分析。")
            elif user.content == "委派研究":
                reply = AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "task",
                            "id": "delegate",
                            "args": {
                                "description": "子任务搜索",
                                "subagent_type": "general-purpose",
                            },
                        }
                    ],
                )
            else:
                reply = AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "internet_search", "id": "search", "args": {"query": user.content}}
                    ],
                )
            return ChatResult(generations=[ChatGeneration(message=reply)])

    async def run():
        settings = settings_for(tmp_path, deepseek_api_key="offline-placeholder")
        agent, control, _ = await build(
            monkeypatch,
            tmp_path,
            ResearchModel(responses=[]),
            settings=settings,
            search_authorized=True,
        )
        result = await execute_task_agent(
            agent,
            run_id=uuid4(),
            instruction="委派研究",
            context=AgentContext(user_id="u", tenant_id="t", tenant_name="租户"),
            control=control,
            settings=settings,
        )
        assert result.status == "succeeded", result
        assert result.result_markdown == "报告：已有来源支持的分析。"
        assert searches == ["子任务搜索"]
        assert bindings[0][1] == {"task", "internet_search", "write_todos", "list_mcp_tools"}
        child = [names for user, names in bindings if user == "子任务搜索"]
        assert child and all(names == {"internet_search", "write_todos", "list_mcp_tools"} for names in child)
        assert not result.result_is_partial

    asyncio.run(run())


@pytest.mark.parametrize(
    "forbidden", ["execute", "write_file", "eval", "task", "ask_user"]
)
def test_child_rejects_forbidden_calls(monkeypatch, tmp_path, forbidden):
    class ChildAttack(Model):
        async def _agenerate(self, messages, **kwargs):
            user = next(m for m in reversed(messages) if isinstance(m, HumanMessage))
            name, args = ("task", {"description": "child", "subagent_type": "general-purpose"})
            if user.content == "child":
                name, args = forbidden, {}
            return ChatResult(
                generations=[
                    ChatGeneration(
                        message=AIMessage(
                            content="",
                            tool_calls=[
                                {"name": name, "args": args, "id": "call"},
                            ],
                        )
                    )
                ]
            )

    async def run():
        agent, control, settings = await build(monkeypatch, tmp_path, ChildAttack(responses=[]))
        outcome = await execute_task_agent(
            agent,
            run_id=uuid4(),
            instruction="parent",
            context=AgentContext(user_id="u", tenant_id="t", tenant_name="租户"),
            control=control,
            settings=settings,
        )
        assert outcome.status == "failed"
        assert outcome.error_code == "tool_not_allowed", outcome

    asyncio.run(run())


def test_batch_with_forbidden_call_executes_no_search(monkeypatch, tmp_path):
    searches = []

    @tool
    async def internet_search(query: str) -> str:
        """Offline search."""
        searches.append(query)
        return "result"

    monkeypatch.setattr(task_agent_module, "build_task_search_tool", lambda key: internet_search)

    async def run():
        agent, _, _ = await build(
            monkeypatch,
            tmp_path,
            Model(
                responses=[
                    AIMessage(
                        content="",
                        tool_calls=[
                            {"name": "internet_search", "args": {"query": "safe"}, "id": "safe"},
                            {"name": "execute", "args": {"command": "denied"}, "id": "bad"},
                        ],
                    )
                ]
            ),
            settings=settings_for(tmp_path, deepseek_api_key="offline"),
            search_authorized=True,
        )
        with pytest.raises(TaskExecutionError, match="不支持"):
            await agent.ainvoke(
                {"messages": [HumanMessage(content="test")]},
                {"configurable": {"thread_id": "task-run:test"}},
            )
        assert not searches

    asyncio.run(run())


def test_stop_and_shared_budget_between_main_and_child(monkeypatch, tmp_path):
    async def run():
        control = TaskRunControl(model_limit=1, tool_limit=3)
        agent, _, settings = await build(
            monkeypatch,
            tmp_path,
            Model(
                responses=[
                    AIMessage(
                        content="",
                        tool_calls=[
                            {
                                "name": "task",
                                "args": {
                                    "description": "child",
                                    "subagent_type": "general-purpose",
                                },
                                "id": "sub",
                            },
                        ],
                    )
                ]
            ),
            control=control,
        )
        outcome = await execute_task_agent(
            agent,
            run_id=uuid4(),
            instruction="parent",
            context=AgentContext(user_id="u", tenant_id="t", tenant_name="租户"),
            control=control,
            settings=settings,
        )
        assert outcome.error_code == "model_limit", outcome
        control.stop()
        with pytest.raises(TaskExecutionError, match="停止"):
            control.consume("tool")

    asyncio.run(run())


def test_file_backend_denies_all_operations():
    backend = TaskReadOnlyBackend()
    assert not hasattr(backend, "execute")
    for response in [
        backend.read("/etc/passwd"),
        backend.ls("/"),
        backend.glob("*"),
        backend.grep("password"),
        backend.write("/x", "content"),
        backend.edit("/x", "before", "after"),
        backend.delete("/x"),
    ]:
        assert response.error
    assert backend.download_files(["/memories/private"])[0].error == "permission_denied"
    assert backend.upload_files([("/x", b"content")])[0].error == "permission_denied"


def test_search_requires_current_authorization_and_configured_key(monkeypatch, tmp_path):
    async def run():
        for authorized, key in [(True, ""), (False, "offline")]:
            agent, control, settings = await build(
                monkeypatch,
                tmp_path,
                Model(
                    responses=[
                        AIMessage(
                            content="",
                            tool_calls=[
                                {"name": "internet_search", "args": {"query": "x"}, "id": "s"}
                            ],
                        ),
                    ]
                ),
                settings=settings_for(tmp_path, deepseek_api_key=key),
                search_authorized=authorized,
            )
            outcome = await execute_task_agent(
                agent,
                run_id=uuid4(),
                instruction="search",
                context=AgentContext(user_id="u", tenant_id="t", tenant_name="租户"),
                control=control,
                settings=settings,
            )
            assert outcome.error_code == "tool_not_allowed"

    asyncio.run(run())


def test_context_and_assembly_reject_chat_capabilities(monkeypatch, tmp_path):
    async def run():
        settings = settings_for(tmp_path)
        with pytest.raises(ValueError, match="不能混入"):
            await build_research_agent(
                settings,
                model=resolved_model(),
                workspace_dir=tmp_path,
                checkpointer=InMemorySaver(),
                mcp_servers={"untrusted": {}},
                unattended=TaskAgentOptions(TaskRunControl(10, 10)),
            )
        context = AgentContext(user_id="u", tenant_id="t", tenant_name="租户")
        for modified in [
            replace(context, memory_enabled=True),
            replace(context, conversation_id="chat"),
        ]:
            with pytest.raises(ValueError, match="上下文"):
                await execute_task_agent(
                    None,
                    run_id=uuid4(),
                    instruction="test",
                    context=modified,
                    control=TaskRunControl(10, 10),
                    settings=settings,
                )

    asyncio.run(run())


def test_context_limit_does_not_offload_or_summarize(monkeypatch, tmp_path):
    calls = []

    class SmallModel(Model):
        async def _agenerate(self, messages, **kwargs):
            calls.append(1)
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="unexpected"))])

    async def run():
        monkeypatch.setattr(
            task_agent_module, "build_chat_model", lambda *a, **k: SmallModel(responses=[])
        )
        model = replace(resolved_model(), context_window=5000)
        settings = settings_for(tmp_path, agent_output_reserve=500, agent_summary_keep_tokens=500)
        control = TaskRunControl(10, 10)
        built = await build_research_agent(
            settings,
            model=model,
            workspace_dir=tmp_path,
            checkpointer=InMemorySaver(),
            unattended=TaskAgentOptions(control),
        )
        agent = built.graph
        result = await execute_task_agent(
            agent,
            run_id=uuid4(),
            instruction="研" * 12000,
            context=AgentContext(user_id="u", tenant_id="t", tenant_name="租户"),
            control=control,
            settings=settings,
        )
        assert result.error_code == "context_limit", result
        assert not calls

    asyncio.run(run())


def test_task_prompt_has_beijing_execution_and_schedule_time(monkeypatch, tmp_path):
    from datetime import UTC, datetime

    from langchain_core.messages import SystemMessage

    from melonclaw.output.content import content_to_text

    prompts = []

    class Capture(Model):
        async def _agenerate(self, messages, **kwargs):
            prompts.extend(
                content_to_text(message.content)
                for message in messages
                if isinstance(message, SystemMessage)
            )
            return ChatResult(
                generations=[ChatGeneration(message=AIMessage(content="有明确日期的报告"))]
            )

    async def run():
        agent, control, settings = await build(
            monkeypatch,
            tmp_path,
            Capture(responses=[]),
            execution_at=datetime(2026, 10, 14, 1, 0, tzinfo=UTC),
            scheduled_for=datetime(2026, 10, 14, 0, 30, tzinfo=UTC),
        )
        outcome = await execute_task_agent(
            agent,
            run_id=uuid4(),
            instruction="整理今日资料",
            context=AgentContext(user_id="u", tenant_id="t", tenant_name="租户"),
            control=control,
            settings=settings,
        )
        assert outcome.status == "succeeded"
        assert any(
            "2026-10-14T09:00:00+08:00" in prompt and "2026-10-14T08:30:00+08:00" in prompt
            for prompt in prompts
        )

    asyncio.run(run())


def test_single_agent_hitting_settings_call_limit_reports_exact_error_code(monkeypatch, tmp_path):
    @tool
    async def internet_search(query: str) -> str:
        """Offline search."""
        return "ok"

    monkeypatch.setattr(task_agent_module, "build_task_search_tool", lambda key: internet_search)

    async def run():
        # 生产路径：TaskRunControl 与 settings 使用完全相同的上限，不应被官方限流器掩盖为 execution_failed。
        settings = settings_for(
            tmp_path,
            deepseek_api_key="offline",
            agent_model_call_limit=2,
            agent_tool_call_limit=10,
        )
        agent, control, _ = await build(
            monkeypatch,
            tmp_path,
            Model(
                responses=[
                    AIMessage(content="", tool_calls=[{"name": "internet_search", "args": {"query": "1"}, "id": "s1"}]),
                    AIMessage(content="", tool_calls=[{"name": "internet_search", "args": {"query": "2"}, "id": "s2"}]),
                    AIMessage(content="never reached"),
                ]
            ),
            settings=settings,
            search_authorized=True,
        )
        outcome = await execute_task_agent(
            agent,
            run_id=uuid4(),
            instruction="循环搜索",
            context=AgentContext(user_id="u", tenant_id="t", tenant_name="租户"),
            control=control,
            settings=settings,
        )
        assert outcome.status == "failed" and outcome.error_code == "model_limit", outcome

        tool_settings = settings_for(
            tmp_path,
            deepseek_api_key="offline",
            agent_model_call_limit=10,
            agent_tool_call_limit=1,
        )
        agent2, control2, _ = await build(
            monkeypatch,
            tmp_path,
            Model(
                responses=[
                    AIMessage(content="", tool_calls=[{"name": "internet_search", "args": {"query": "1"}, "id": "s1"}]),
                    AIMessage(content="", tool_calls=[{"name": "internet_search", "args": {"query": "2"}, "id": "s2"}]),
                    AIMessage(content="never reached"),
                ]
            ),
            settings=tool_settings,
            search_authorized=True,
        )
        outcome2 = await execute_task_agent(
            agent2,
            run_id=uuid4(),
            instruction="多次工具调用",
            context=AgentContext(user_id="u", tenant_id="t", tenant_name="租户"),
            control=control2,
            settings=tool_settings,
        )
        assert outcome2.status == "failed" and outcome2.error_code == "tool_limit", outcome2

    asyncio.run(run())


def test_search_failure_is_recoverable_and_invalid_tool_calls_still_block_forbidden(monkeypatch, tmp_path):
    from langchain_core.tools import ToolException

    @tool
    async def broken_search(query: str) -> str:
        """Broken search."""
        raise ToolException("公开搜索暂不可用，请跳过公开搜索环节并在结果中说明。")

    monkeypatch.setattr(task_agent_module, "build_task_search_tool", lambda key: broken_search)

    async def run():
        settings = settings_for(tmp_path, deepseek_api_key="offline")
        agent, control, _ = await build(
            monkeypatch,
            tmp_path,
            Model(
                responses=[
                    AIMessage(content="", tool_calls=[{"name": "internet_search", "args": {"query": "news"}, "id": "s1"}]),
                    AIMessage(content="公开搜索暂不可用，已跳过网络检索并完成其余说明。"),
                ]
            ),
            settings=settings,
            search_authorized=True,
        )
        outcome = await execute_task_agent(
            agent,
            run_id=uuid4(),
            instruction="总结今日公开新闻",
            context=AgentContext(user_id="u", tenant_id="t", tenant_name="租户"),
            control=control,
            settings=settings,
        )
        assert outcome.status == "succeeded", outcome
        assert "公开搜索暂不可用" in outcome.result_markdown

        # 禁用工具即便参数格式损坏也必须立即拒绝。
        agent_bad, control_bad, _ = await build(
            monkeypatch,
            tmp_path,
            Model(
                responses=[
                    AIMessage(
                        content="",
                        invalid_tool_calls=[{"name": "execute", "args": "{bad", "id": "b1", "error": "parse"}],
                    )
                ]
            ),
            settings=settings,
        )
        blocked = await execute_task_agent(
            agent_bad,
            run_id=uuid4(),
            instruction="尝试坏参数调用禁用工具",
            context=AgentContext(user_id="u", tenant_id="t", tenant_name="租户"),
            control=control_bad,
            settings=settings,
        )
        assert blocked.status == "failed" and blocked.error_code == "tool_not_allowed", blocked

        # 允许工具仅返回畸形工具调用时（即使带中间文本），不能误落为 empty_result 或草稿成功，须报 tool_protocol_error。
        agent_proto, control_proto, _ = await build(
            monkeypatch,
            tmp_path,
            Model(
                responses=[
                    AIMessage(
                        content="准备搜索...",
                        invalid_tool_calls=[{"name": "internet_search", "args": "{bad", "id": "b2", "error": "parse"}],
                    )
                ]
            ),
            settings=settings,
            search_authorized=True,
        )
        proto_outcome = await execute_task_agent(
            agent_proto,
            run_id=uuid4(),
            instruction="坏参数调用允许工具",
            context=AgentContext(user_id="u", tenant_id="t", tenant_name="租户"),
            control=control_proto,
            settings=settings,
        )
        assert proto_outcome.status == "failed" and proto_outcome.error_code == "tool_protocol_error", proto_outcome

    asyncio.run(run())


def test_context_editing_uses_two_chars_per_token_and_keeps_per_tool_limits(monkeypatch, tmp_path):
    from langchain.agents.middleware import ContextEditingMiddleware, ToolCallLimitMiddleware

    captured_middleware = []
    original_create = task_agent_module.create_deep_agent
    original_controls = task_agent_module.build_agent_controls

    def patched_controls(*args, **kwargs):
        items = list(original_controls(*args, **kwargs))
        items.append(ToolCallLimitMiddleware(tool_name="custom_mcp_tool", run_limit=3, exit_behavior="continue"))
        return items

    def spy_create(*args, **kwargs):
        captured_middleware.extend(kwargs["middleware"])
        return original_create(*args, **kwargs)

    monkeypatch.setattr(task_agent_module, "build_agent_controls", patched_controls)
    monkeypatch.setattr(task_agent_module, "create_deep_agent", spy_create)

    async def run():
        await build(monkeypatch, tmp_path, Model(responses=[AIMessage(content="ok")]))
        per_tool = [m for m in captured_middleware if isinstance(m, ToolCallLimitMiddleware)]
        assert all(m.tool_name is not None for m in per_tool)
        names = {m.tool_name for m in per_tool}
        assert {"internet_search", "custom_mcp_tool"} <= names
        editors = [m for m in captured_middleware if isinstance(m, ContextEditingMiddleware)]
        assert len(editors) == 1
        # 与 TaskContextLimitMiddleware 一致：100 个汉字按 chars_per_token=2.0 估算约为 50+ Token（非 25 Token）。
        assert editors[0].token_counter([HumanMessage(content="汉" * 100)]) >= 50

    asyncio.run(run())


def test_subagent_does_not_receive_full_history_and_reuses_mcp_discovery(monkeypatch, tmp_path):
    from melonclaw.tool.tools import McpDiscoveryResult

    seen_prompts: dict[str, list[str]] = {"main": [], "child": []}

    class FakeHistoryProvider:
        async def hydrate(self, context, message_id):
            return {
                "history_messages": [AIMessage(content="历史正文：第1集完整内容")],
                "completed_runs": 1,
            }

        async def read_history(self, context, **kwargs):
            return {"text": "历史正文", "offset": 0, "next_offset": None, "total_chars": 4, "completed_runs": 1}

    class SplitModel(Model):
        async def _agenerate(self, messages, **kwargs):
            text = "\n".join(str(m.content) for m in messages)
            user = next(m for m in reversed(messages) if isinstance(m, HumanMessage))
            if user.content == "只查一个指标":
                seen_prompts["child"].append(text)
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content="子任务结果：42"))])
            seen_prompts["main"].append(text)
            if any(isinstance(m, ToolMessage) for m in messages):
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content="主任务汇总：42"))])
            return ChatResult(
                generations=[
                    ChatGeneration(
                        message=AIMessage(
                            content="",
                            tool_calls=[
                                {
                                    "name": "task",
                                    "id": "sub1",
                                    "args": {"description": "只查一个指标", "subagent_type": "general-purpose"},
                                }
                            ],
                        )
                    )
                ]
            )

    async def forbidden_discover(*args, **kwargs):
        raise AssertionError("传入预发现 mcp_discovery 时不应重新网络发现")

    monkeypatch.setattr("melonclaw.tool.tools.discover_mcp_tools", forbidden_discover)

    @tool("mcp__demo__ping")
    def demo_ping() -> str:
        """Demo MCP tool."""
        return "pong"

    demo_ping.metadata = {"mcp": True, "mcp_server": "demo"}
    discovery = McpDiscoveryResult(
        tools=(demo_ping,),
        catalog={"demo": ("mcp__demo__ping",)},
    )

    async def run():
        agent, control, settings = await build(
            monkeypatch,
            tmp_path,
            SplitModel(responses=[]),
            history_provider=FakeHistoryProvider(),
            mcp_servers={"demo": {"transport": "streamable_http", "url": "https://example.invalid/mcp"}},
            mcp_discovery=discovery,
        )
        outcome = await execute_task_agent(
            agent,
            run_id=uuid4(),
            instruction="主任务请求",
            context=AgentContext(user_id="u", tenant_id="t", tenant_name="租户"),
            control=control,
            settings=settings,
        )
        assert outcome.status == "succeeded", outcome
        assert seen_prompts["main"] and "第1集完整内容" in seen_prompts["main"][0]
        assert seen_prompts["child"] and "第1集完整内容" not in seen_prompts["child"][0]

    asyncio.run(run())


