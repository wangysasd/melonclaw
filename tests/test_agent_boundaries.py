"""锁定框架真实图。分别观察编译、绑定和执行。"""
import asyncio
from types import SimpleNamespace

import deepagents.graph
import deepagents.middleware.subagents
import pytest
from deepagents.backends import StateBackend
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from test_task_agent import Model, resolved_model, settings_for

from melonclaw.agent import chat as agent
from melonclaw.agent import task as task_agent
from melonclaw.core.task_policy import TaskRunControl
from melonclaw.middleware.file_ordering import FileOperationOrderingMiddleware


@pytest.mark.parametrize("mutation", ["write_file", "edit_file", "delete"])
@pytest.mark.parametrize("path,same", [("/a/b", True), ("a/b", True), ("/./a//b", True), ("/other/b", False)])
@pytest.mark.parametrize("sync", [True, False])
def test_file_ordering_keeps_pairing(mutation, path, same, sync):
    calls = [
        {"name": "read_file", "args": {"file_path": path}, "id": "read"},
        {"name": mutation, "args": {"file_path": "/a/b"}, "id": "change"},
    ]
    request = SimpleNamespace(tool_call=calls[0], state={"messages": [AIMessage(content="", tool_calls=calls)]})
    guard = FileOperationOrderingMiddleware()
    seen = []

    def read(req):
        seen.append(req)
        return ToolMessage(content="read", tool_call_id="read")

    async def aread(req):
        return read(req)

    result = guard.wrap_tool_call(request, read) if sync else asyncio.run(guard.awrap_tool_call(request, aread))
    assert result.tool_call_id == "read"
    assert result.status == ("error" if same else "success")
    assert seen == ([] if same else [request])


@pytest.mark.parametrize("background", [False, True], ids=["chat", "task"])
@pytest.mark.parametrize("enabled", [True, False], ids=["interactive", "minimal"])
def test_final_graph_slots_and_binding(monkeypatch, tmp_path, background, enabled):
    compiled, visible = {}, []

    def capture(module, role):
        create = module.create_agent

        def traced(*args, **kwargs):
            graph = create(*args, **kwargs)
            compiled[role] = (kwargs["middleware"], set(graph.nodes["tools"].bound.tools_by_name))
            return graph

        monkeypatch.setattr(module, "create_agent", traced)

    capture(deepagents.graph, "main")
    capture(deepagents.middleware.subagents, "child")

    class Recording(Model):
        def bind_tools(self, tools, **kwargs):
            visible.append({t.name for t in tools})
            return self

    model = Recording(responses=[
        AIMessage(content="", tool_calls=[{"name": "task", "id": "delegate",
            "args": {"description": "child", "subagent_type": "general-purpose"}}]),
        AIMessage(content="child done"), AIMessage(content="done"),
    ])
    monkeypatch.setattr(task_agent if background else agent, "build_chat_model", lambda *a, **k: model)

    async def run():
        opts = ({"unattended": task_agent.TaskAgentOptions(
            TaskRunControl(10, 10), history_provider=object())} if background else {
            "client_capabilities": ["user_input_v1"] if enabled else [],
            "runtime_backend": StateBackend(), "environment_provider": object(),
            "skill_install_provider": object(), "mcp_install_provider": object(),
            "task_configuration_provider": object(),
        })
        built = await agent.build_research_agent(
            settings_for(tmp_path, agent_todo_enabled=enabled, agent_interpreter_enabled=enabled),
            model=resolved_model(), workspace_dir=tmp_path, checkpointer=InMemorySaver(), **opts,
        )
        graph = built.graph
        result = await graph.ainvoke({"messages": [HumanMessage(content="parent", id="u")]},
                                    {"configurable": {"thread_id": "t"}})
        assert result["messages"][-1].content == "done"

    asyncio.run(run())
    assert len(visible) == 3
    for role, bound in zip(("main", "child"), visible[:2], strict=True):
        stack, registered = compiled[role]
        names = [m.name for m in stack]
        assert names.count("SummarizationMiddleware") == names.count("TodoListMiddleware") == 1
        assert names.count("FilesystemMiddleware") == 1
        assert ("write_todos" in bound) == enabled
        assert ("task" in registered) == (role == "main")
        assert ("ask_user" in registered) == (enabled and not background and role == "main")
        assert ("eval" in registered) == (enabled and not background and role == "main")
        assert ("UserInputGuardMiddleware" in names) == ("ask_user" in registered)
        assert bound <= registered
        if background:
            assert not bound & {"execute", "read_file", "confirm_skill_install", "write_file", "configure_task"}
            assert ("complete_task" in bound) == (role == "main")
            assert "TaskPolicyMiddleware" in names
        else:
            assert {"confirm_skill_install", "test_mcp_install"} <= registered
            assert "HumanInTheLoopMiddleware" in names
            assert ("configure_task" in registered) == (role == "main")
            assert ("confirm_environment_change" in registered) == (role == "main")
            assert "ToolNameGuardMiddleware" in names and "FileOperationOrderingMiddleware" in names


@pytest.mark.parametrize("delegate", [False, True])
def test_real_parallel_file_batch_defers_alias_read(monkeypatch, tmp_path, delegate):
    writes = [{"name": "write_file", "id": "w", "args": {"file_path": "/result", "content": "ok"}},
              {"name": "read_file", "id": "r", "args": {"file_path": "./result"}}]
    answers = [AIMessage(content="", tool_calls=writes), AIMessage(content="done")]
    if delegate:
        answers.insert(0, AIMessage(content="", tool_calls=[{"name": "task", "id": "t",
            "args": {"description": "child", "subagent_type": "general-purpose"}}]))
        answers.append(AIMessage(content="done"))
    results = {}

    class Capture(Model):
        async def _agenerate(self, messages, **kwargs):
            results.update({m.tool_call_id: m for m in messages if isinstance(m, ToolMessage)})
            return await super()._agenerate(messages, **kwargs)

    monkeypatch.setattr(agent, "build_chat_model", lambda *a, **k: Capture(responses=answers))

    async def run():
        built = await agent.build_research_agent(settings_for(tmp_path), model=resolved_model(),
            workspace_dir=tmp_path, checkpointer=InMemorySaver())
        graph = built.graph
        await graph.ainvoke({"messages": [HumanMessage(content="start", id="u")]},
                            {"configurable": {"thread_id": "parallel"}})
        assert results["w"].status == "success"
        assert results["r"].status == "error" and "延后" in results["r"].content
        assert (tmp_path / "result").read_text() == "ok"

    asyncio.run(run())


def test_build_result_isolated_from_mutable_skill_list(monkeypatch, tmp_path):
    model = Model(responses=[AIMessage(content="ok")])
    monkeypatch.setattr(agent, "build_chat_model", lambda *a, **k: model)
    refs = ({"id": "user:demo", "name": "demo"},)
    built = asyncio.run(agent.build_research_agent(settings_for(tmp_path), model=resolved_model(),
        workspace_dir=tmp_path, checkpointer=InMemorySaver(), skill_references=refs))
    refs[0]["name"] = "changed"
    assert built.skill_references[0]["name"] == "demo"
    with pytest.raises(TypeError):
        built.skill_references[0]["name"] = "spoof"
    assert not built.usage_enabled and not built.mcp_failed
    assert built.resolved_model.profile_id == "offline"
    assert not any(k.startswith("melonclaw_") for k in vars(built.graph))


def test_configure_rejects_uninspected_save(monkeypatch, tmp_path):
    from unittest.mock import AsyncMock

    provider = SimpleNamespace(configure=AsyncMock())
    model = Model(responses=[AIMessage(content="", tool_calls=[{
        "name": "configure_task", "id": "save", "args": {
            "action": "save", "expected_version": 0, "changes": {"enabled": False},
        },
    }]), AIMessage(content="done")])
    monkeypatch.setattr(agent, "build_chat_model", lambda *a, **k: model)

    async def run():
        built = await agent.build_research_agent(settings_for(tmp_path), model=resolved_model(),
            workspace_dir=tmp_path, checkpointer=InMemorySaver(), task_configuration_provider=provider)
        result = await built.graph.ainvoke({"messages": [HumanMessage(content="save", id="u")]},
            {"configurable": {"thread_id": "save"}},
            context=agent.AgentContext(user_id="user", tenant_id="tenant", tenant_name="tenant", user_message_id="u"))
        assert "inspect_required" in result["messages"][-2].content
        provider.configure.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.parametrize("sibling", ["write_file", "ask_user"])
def test_real_mixed_question_has_no_side_effects(monkeypatch, tmp_path, sibling):
    question = {"question": "continue?"}
    args = {"file_path": "/forbidden", "content": "bad"} if sibling == "write_file" else question
    model = Model(responses=[AIMessage(content="", tool_calls=[
        {"name": "ask_user", "id": "first", "args": question},
        {"name": sibling, "id": "second", "args": args},
    ]), AIMessage(content="done")])
    monkeypatch.setattr(agent, "build_chat_model", lambda *a, **k: model)

    async def run():
        built = await agent.build_research_agent(settings_for(tmp_path), model=resolved_model(),
            workspace_dir=tmp_path, checkpointer=InMemorySaver(), client_capabilities=["user_input_v1"])
        result = await built.graph.ainvoke({"messages": [HumanMessage(content="ask", id="u")]},
            {"configurable": {"thread_id": "mixed"}})
        assert not result.get("__interrupt__")
        assert [(m.tool_call_id, m.status) for m in result["messages"] if isinstance(m, ToolMessage)] == [
            ("first", "error"), ("second", "error")]
        assert result["messages"][-1].content == "done"
        assert not (tmp_path / "forbidden").exists()

    asyncio.run(run())
