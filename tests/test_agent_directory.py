"""工具池阈值、授权和跨图失效。"""
import asyncio
import json
import os

import pytest
from deepagents.backends import StateBackend
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import StructuredTool
from langgraph.checkpoint.memory import InMemorySaver
from test_task_agent import Model, resolved_model, settings_for

from melonclaw.agent import chat as agent
from melonclaw.agent import task as task_agent
from melonclaw.agent.directory import build_directory
from melonclaw.agent.profile import CHAT_CHILD, CHAT_MAIN, TASK_CHILD, TASK_MAIN
from melonclaw.core.task_policy import TaskRunControl
from melonclaw.middleware import tool_selection


def read(name):
    return StructuredTool.from_function(lambda: name, name=name, description="Read offline",
                                        metadata={"mcp": True})


@pytest.mark.parametrize("profile", [CHAT_MAIN, CHAT_CHILD, TASK_MAIN, TASK_CHILD],
                         ids=["chat", "chat-child", "task", "task-child"])
@pytest.mark.parametrize("n,limit", [(0, 16), (15, 16), (16, 16), (17, 16), (1, 1), (2, 1)])
def test_directory_counts_authorized_unique_candidates(monkeypatch, tmp_path, profile, n, limit):
    created = []
    selector = tool_selection.LLMToolSelectorMiddleware

    def capture(**kwargs):
        created.append(kwargs["max_tools"])
        return selector(**kwargs)

    monkeypatch.setattr(tool_selection, "LLMToolSelectorMiddleware", capture)
    tools = [read(f"candidate_{i}") for i in range(n)] + [read("list_mcp_tools")]
    permitted = frozenset(t.name for t in tools)
    result = build_directory([*tools, *tools, read("revoked")], profile, Model(responses=[]),
                             settings_for(tmp_path, tool_pool_size=limit), allowed=permitted)
    assert len(result.candidates) == n
    assert created == ([min(limit, 8)] if n > limit else [])
    assert {t.name for t in result.tools} == permitted | ({"find_tools"} if n > limit else set())
    assert len(result.tools) == n + 1 + int(n > limit)
    assert not result.resolver()("revoked", None)


def test_conflicting_tool_is_never_silently_overwritten(tmp_path):
    with pytest.raises(ValueError, match="重复"):
        build_directory([read("same"), read("same")], CHAT_MAIN, Model(responses=[]), settings_for(tmp_path))


@pytest.mark.parametrize("background", [False, True])
@pytest.mark.parametrize("large", [False, True])
def test_parent_and_child_bind_only_their_own_mode(monkeypatch, tmp_path, background, large):
    bound, prompts = [], []

    class Capture(Model):
        def bind_tools(self, tools, **kwargs):
            bound.append([t.name for t in tools])
            return self

        async def _agenerate(self, messages, **kwargs):
            prompts.append(messages[0].text)
            return await super()._agenerate(messages, **kwargs)

    model = Capture(responses=[
        AIMessage(content="", tool_calls=[{"name": "task", "id": "d", "args": {
            "description": "child", "subagent_type": "general-purpose"}}]),
        AIMessage(content="child done"), AIMessage(content="done"),
    ])

    async def catalog(*a, **kw):
        names = ["read_a", "read_b"] if large else ["read_a"]
        return [read(n) for n in names + ([] if background else ["render_ui"])]

    module = task_agent if background else agent
    monkeypatch.setattr(module, "build_mcp_tools" if background else "build_agent_tools", catalog)
    monkeypatch.setattr(module, "build_chat_model", lambda *a, **k: model)

    async def run():
        opts = ({"unattended": task_agent.TaskAgentOptions(TaskRunControl(20, 20))} if background
                else {"runtime_backend": StateBackend(), "skill_install_provider": object()})
        built = await agent.build_research_agent(settings_for(tmp_path, tool_pool_size=1),
            workspace_dir=tmp_path, model=resolved_model(), checkpointer=InMemorySaver(), **opts)
        await built.graph.ainvoke({"messages": [HumanMessage(id="u", content="start")]},
                                  {"configurable": {"thread_id": "modes"}})
        assert len(bound) == len(prompts) == 3
        for index, names in enumerate(bound):
            discovery = large or (not background and index != 1)
            assert ("find_tools" in names) == ("find_tools" in prompts[index]) == discovery
            assert ("read_a" in names) != discovery
            assert ("confirm_skill_install" in names) != background
            assert len(names) == len(set(names))
            if index == 1:
                assert "complete_task" not in prompts[index] and "task" not in names

    asyncio.run(run())


@pytest.mark.skipif(not os.getenv("MELONCLAW_TEST_DATABASE_URL"), reason="需要隔离 PostgreSQL 测试连接")
def test_postgres_large_direct_large_cannot_resurrect_old_pool(monkeypatch, tmp_path):
    from test_langfuse_chat_postgres import chat_runtime
    from test_task_postgres import database_fixture

    calls = []
    visible = []

    class Capture(Model):
        def bind_tools(self, tools, **kwargs):
            visible.append({t.name for t in tools})
            return self

        def with_structured_output(self, *a, **kw):
            calls.append(True)
            raise AssertionError("精确加载、目录切换不应触发选择模型")

    async def run():
        async with database_fixture() as storage, chat_runtime(storage, tmp_path, None) as chat:
            config = {"configurable": {"thread_id": "cross-threshold"}}
            async def turn(names, index, *responses):
                async def catalog(*args, **kwargs):
                    return [read(n) for n in names]

                monkeypatch.setattr(agent, "build_agent_tools", catalog)
                monkeypatch.setattr(agent, "build_chat_model", lambda *a, **k: Capture(responses=list(responses)))
                built = await agent.build_research_agent(settings_for(tmp_path, tool_pool_size=1),
                    workspace_dir=tmp_path, model=resolved_model(), checkpointer=chat.runtime.checkpointer,
                    runtime_backend=StateBackend())
                await built.graph.ainvoke({"messages": [HumanMessage(id=str(index), content="query")]}, config)
                return built.graph, (await built.graph.aget_state(config)).values

            done = AIMessage(content="done")
            graph, first = await turn(["a", "b"], 1, AIMessage(content="", tool_calls=[
                {"name": "find_tools", "id": "exact", "args": {"tool_names": ["a"]}},
            ]), done)
            assert first["tool_pool"]["names"] == ["a"] and "a" in visible[-1]
            await graph.aupdate_state(config, {
                "messages": [AIMessage(content="", tool_calls=[{"id": "old", "name": "find_tools",
                    "args": {"query": "stale"}}]), ToolMessage(content='{"status":"queued"}',
                    name="find_tools", id="tool-discovery:old", tool_call_id="old")],
                "tool_requests": [{"id": "old", "query": "stale", "turn_id": "1"}],
            }, as_node="tools")
            graph, second = await turn(["b"], 2, AIMessage(content="ok"))
            assert not second.get("tool_pool") and not second["tool_requests"]
            assert "find_tools" not in graph.nodes["tools"].bound.tools_by_name
            assert "b" in visible[-1] and "a" not in visible[-1]
            receipt, = [m for m in second["messages"] if m.id == "tool-discovery:old"]
            assert receipt.tool_call_id == "old" and json.loads(receipt.content)["status"] == "unavailable"
            _, last = await turn(["a", "b"], 3, AIMessage(content="done"))
            assert not last["tool_pool"]["names"] and not last["tool_requests"]
            assert "a" not in visible[-1] and "find_tools" in visible[-1]
            assert calls == []

    asyncio.run(run())


def test_direct_background_rejects_forged_discovery(monkeypatch, tmp_path):
    from test_task_agent import build
    from test_task_resources import execute

    async def run():
        graph, control, settings = await build(monkeypatch, tmp_path, Model(responses=[
            AIMessage(content="", tool_calls=[{"id": "fake", "name": "find_tools", "args": {"query": "x"}}]),
        ]))
        result = await execute(graph, control, settings)
        assert result.error_code == "tool_not_allowed"
        assert control._tool_calls == 0 and not control._discoveries

    asyncio.run(run())


@pytest.mark.parametrize("limit", [1, 5], ids=["discovery", "direct"])
def test_pinned_and_skill_tools_count_once_in_outgoing_context(monkeypatch, tmp_path, limit):
    from dataclasses import replace

    from melonclaw.core.agent_context import AgentContext
    from melonclaw.middleware import usage_observation

    directory = tmp_path / "skills" / "finance"
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(
        "---\nname: finance\ndescription: Offline\nmetadata:\n"
        "  include_tools: quote search_knowledge revoked\n---\n# Finance\n"
    )
    bound, counted = [], []
    counter = usage_observation.count_tokens_approximately

    def observe(messages, *, tools):
        counted.append([t.name for t in tools])
        return counter(messages, tools=tools)

    async def catalog(*args, **kwargs):
        return [read("quote"), read("spare")]

    class Capture(Model):
        def bind_tools(self, tools, **kwargs):
            bound.append([t.name for t in tools])
            return self

    model = Capture(responses=[AIMessage(content="", tool_calls=[{
        "name": "read_file", "id": "skill", "args": {"file_path": "/skills/finance/SKILL.md"},
    }]), AIMessage(content="done")])
    monkeypatch.setattr(agent, "build_agent_tools", catalog)
    monkeypatch.setattr(agent, "build_chat_model", lambda *a, **k: model)
    monkeypatch.setattr(usage_observation, "count_tokens_approximately", observe)

    async def run():
        settings = replace(settings_for(tmp_path, tool_pool_size=limit), agent_usage_enabled=True)
        built = await agent.build_research_agent(settings, workspace_dir=tmp_path / "work",
            model=resolved_model(), checkpointer=InMemorySaver(), knowledge_provider=object(),
            skill_dirs=(("/skills/", tmp_path / "skills"),))
        context = AgentContext(user_id="u", tenant_id="t", tenant_name="t", knowledge_base_ids=("kb",))
        config = {"configurable": {"thread_id": "disclosure"}}
        events = [e async for e in built.graph.astream(
            {"messages": [HumanMessage(content="read", id="u")]}, config, context=context, stream_mode="custom")]
        assert len([e for e in events if e.get("type") == "context_usage"]) == 2
        assert not any(e.get("kind") == "selection" or e.get("phase") == "selecting_tools" for e in events)
        assert len(bound) == 2 and bound == counted
        assert ("quote" in bound[0]) == (limit == 5)
        assert ("find_tools" in bound[0]) == (limit == 1)
        assert {"list_knowledge_bases", "search_knowledge", "open_knowledge_document"} <= set(bound[0])
        assert "quote" in bound[1] and "revoked" not in bound[1]
        assert len(set(bound[1])) == len(bound[1])
        assert not (await built.graph.aget_state(config)).values.get("tool_pool", {}).get("names")

    asyncio.run(run())
