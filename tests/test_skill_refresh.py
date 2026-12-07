"""真实 Deep Agent 图验证同一会话跨轮更新摘要，而不是只测返回字段。"""

import asyncio

from deepagents import create_deep_agent
from deepagents.backends import FilesystemBackend
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from melonclaw.middleware.skill_refresh import SkillRefreshMiddleware


class ToolModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def test_same_checkpoint_uses_current_authorized_skill_catalog(tmp_path):
    directory = tmp_path / "skills/demo"
    directory.mkdir(parents=True)
    path = directory / "SKILL.md"
    path.write_text("---\nname: demo\ndescription: first\n---\n# Demo")
    backend = FilesystemBackend(root_dir=tmp_path, virtual_mode=True)
    checkpointer = InMemorySaver()
    model = ToolModel(responses=[AIMessage(content="ok")])
    agent = create_deep_agent(model=model, backend=backend, skills=["/skills/"],
                             middleware=[SkillRefreshMiddleware(backend, ["/skills/"])],
                             checkpointer=checkpointer)
    agent.melonclaw_skill_references = []  # Compiled graph 支持应用层快照标记。
    config = {"configurable": {"thread_id": "same-thread"}}

    async def run():
        await agent.ainvoke({"messages": [{"role": "user", "content": "one"}]}, config)
        state = await agent.aget_state(config)
        assert state.values["skills_metadata"][0]["description"] == "first"
        path.write_text("---\nname: demo\ndescription: second\n---\n# Demo")
        await agent.ainvoke({"messages": [{"role": "user", "content": "two"}]}, config)
        state = await agent.aget_state(config)
        assert state.values["skills_metadata"][0]["description"] == "second"
        # 用空授权目录重新组装，但沿用同一 Checkpoint。
        empty = create_deep_agent(model=model, backend=backend,
                                 middleware=[SkillRefreshMiddleware(backend, [])],
                                 checkpointer=checkpointer)
        await empty.ainvoke({"messages": [{"role": "user", "content": "three"}]}, config)
        state = await empty.aget_state(config)
        assert state.values["skills_metadata"] == []

    asyncio.run(run())


def test_cached_snapshot_avoids_rescanning_immutable_skills(tmp_path):
    directory = tmp_path / "skills/demo"
    directory.mkdir(parents=True)
    path = directory / "SKILL.md"
    path.write_text("---\nname: demo\ndescription: snapshot-v1\n---\n# Demo")
    backend = FilesystemBackend(root_dir=tmp_path, virtual_mode=True)
    middleware = SkillRefreshMiddleware(backend, ["/skills/"], cache_snapshot=True)
    calls = 0
    original = middleware.loader.abefore_agent

    async def counted(*args, **kwargs):
        nonlocal calls
        calls += 1
        return await original(*args, **kwargs)

    middleware.loader.abefore_agent = counted

    async def run():
        first = await middleware.abefore_agent({}, None, {})
        second = await middleware.abefore_agent({}, None, {})
        assert calls == 1
        assert first["skills_metadata"][0]["description"] == "snapshot-v1"
        assert second["skills_metadata"][0]["description"] == "snapshot-v1"
        # 返回副本，防止外部修改污染缓存
        first["skills_metadata"].clear()
        third = await middleware.abefore_agent({}, None, {})
        assert len(third["skills_metadata"]) == 1

    asyncio.run(run())


def test_reading_skill_discloses_only_authorized_include_tools_without_find_tools(
    monkeypatch, tmp_path,
):
    from langchain_core.messages import HumanMessage, ToolMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from langchain_core.tools import tool

    from melonclaw.core import agent as agent_module
    from melonclaw.core.agent import AgentContext, build_research_agent
    from melonclaw.core.config import Settings
    from melonclaw.core.model_catalog import ResolvedModel

    skill_dir = tmp_path / "skills_shared" / "finance-brief"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: finance-brief\n"
        "description: 财务简报流程\n"
        "metadata:\n"
        "  include_tools: mcp_authorized_quote mcp_unauthorized_secret\n"
        "---\n"
        "# 财务简报\n调用 mcp_authorized_quote 查询行情。\n",
        encoding="utf-8",
    )

    executed = []

    @tool("mcp_authorized_quote")
    def mcp_authorized_quote(symbol: str) -> str:
        """Fetch authorized market quote."""
        executed.append(symbol)
        return f"quote:{symbol}:100.5"

    seen_bound_tools: list[set[str]] = []

    class CapturingToolModel(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            names = {
                tool_item.name if hasattr(tool_item, "name") else str(tool_item.get("name", ""))
                for tool_item in tools
            }
            seen_bound_tools.append(names)
            return self

        async def _agenerate(self, messages, **kwargs):
            step = len(seen_bound_tools)
            if step == 1:
                return ChatResult(generations=[ChatGeneration(message=AIMessage(
                    content="",
                    tool_calls=[{
                        "name": "read_file",
                        "args": {"file_path": "/skills/finance-brief/SKILL.md"},
                        "id": "r1",
                    }],
                ))])
            if step == 2:
                return ChatResult(generations=[ChatGeneration(message=AIMessage(
                    content="",
                    tool_calls=[{
                        "name": "mcp_authorized_quote",
                        "args": {"symbol": "600519"},
                        "id": "q1",
                    }],
                ))])
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="done"))])

    async def fake_build_tools(*args, **kwargs):
        return [mcp_authorized_quote]

    model = CapturingToolModel(responses=[])
    monkeypatch.setattr(agent_module, "build_chat_model", lambda *args, **kwargs: model)
    monkeypatch.setattr(agent_module, "build_agent_tools", fake_build_tools)

    async def run():
        settings = Settings(
            workspace_root=tmp_path / "ws",
            data_root=tmp_path / "data",
            agent_usage_enabled=False,
            agent_todo_enabled=False,
        )
        resolved = ResolvedModel(
            profile_id="offline",
            display_name="offline",
            source="custom",
            adapter_type="openai_compatible",
            provider="offline",
            model_name="offline",
            base_url="https://offline.invalid/v1",
            api_key="offline-placeholder",
        )
        agent = await build_research_agent(
            settings,
            workspace_dir=tmp_path / "ws" / "conv",
            model=resolved,
            checkpointer=InMemorySaver(),
            skill_dirs=(("/skills/", tmp_path / "skills_shared"),),
        )
        cfg = {"configurable": {"thread_id": "skill-tool-disclosure"}}
        context = AgentContext(
            user_id="u1",
            tenant_id="t1",
            tenant_name="default",
            user_message_id="m1",
        )
        result = await agent.ainvoke(
            {"messages": [HumanMessage(id="m1", content="按财务简报查 600519")]},
            cfg,
            context=context,
        )
        assert result["messages"][-1].content == "done"
        assert executed == ["600519"]
        # 第 1 次模型调用前尚未读 Skill：目录工具仍被 ToolPoolMiddleware 隐藏
        assert "mcp_authorized_quote" not in seen_bound_tools[0]
        # 读完 SKILL.md 后第 2 次模型调用：无需 find_tools，仅披露已授权工具
        assert "mcp_authorized_quote" in seen_bound_tools[1]
        assert "mcp_unauthorized_secret" not in seen_bound_tools[1]
        tool_msgs = [m for m in result["messages"] if isinstance(m, ToolMessage)]
        assert any(m.name == "mcp_authorized_quote" and m.content == "quote:600519:100.5" for m in tool_msgs)

        # SkillFilterMiddleware 显式排除该 Skill 时，不再披露其关联工具
        seen_bound_tools.clear()
        filtered_model = CapturingToolModel(responses=[])

        async def _answer_only(messages, **kwargs):
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="filtered"))])

        filtered_model._agenerate = _answer_only
        monkeypatch.setattr(agent_module, "build_chat_model", lambda *args, **kwargs: filtered_model)
        filtered_agent = await build_research_agent(
            settings,
            workspace_dir=tmp_path / "ws" / "conv",
            model=resolved,
            checkpointer=InMemorySaver(),
            skill_dirs=(("/skills/", tmp_path / "skills_shared"),),
        )
        await filtered_agent.ainvoke(
            {
                "messages": [
                    HumanMessage(id="m2", content="不启用该技能"),
                    AIMessage(
                        content="",
                        tool_calls=[{
                            "name": "read_file",
                            "args": {"file_path": "/skills/finance-brief/SKILL.md"},
                            "id": "r2",
                        }],
                    ),
                    ToolMessage(content="skill body", tool_call_id="r2", name="read_file"),
                ]
            },
            {"configurable": {"thread_id": "skill-tool-filtered", "skills": []}},
            context=AgentContext(
                user_id="u1",
                tenant_id="t1",
                tenant_name="default",
                user_message_id="m2",
                selected_skills=(),
            ),
        )
        assert "mcp_authorized_quote" not in seen_bound_tools[0]

    asyncio.run(run())


def test_authorized_skill_tool_resolver_and_unattended_disclosure(monkeypatch, tmp_path):
    from langchain_core.messages import HumanMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from langchain_core.tools import tool

    from melonclaw.core import task_agent as task_agent_module
    from melonclaw.core.agent import AgentContext
    from melonclaw.core.config import Settings
    from melonclaw.core.model_catalog import ResolvedModel
    from melonclaw.core.task_agent import TaskAgentOptions, build_unattended_agent
    from melonclaw.core.task_policy import TaskRunControl
    from melonclaw.middleware.skill_refresh import build_authorized_skill_tool_resolver

    @tool("confirm_environment_change")
    def confirm_environment_change() -> str:
        """Main-only sensitive tool."""
        return "env"

    @tool("mcp_report_fetch")
    def mcp_report_fetch() -> str:
        """Authorized MCP tool."""
        return "report-ok"

    mcp_report_fetch.metadata = {"mcp": True}

    resolver = build_authorized_skill_tool_resolver(
        [confirm_environment_change, mcp_report_fetch],
        allowed_names={"mcp_report_fetch"},
    )
    assert resolver("mcp_report_fetch", None) == [mcp_report_fetch]
    assert resolver("confirm_environment_change", None) == []
    assert resolver("mcp_report", None) == []

    skill_dir = tmp_path / "task_skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: daily-report\n"
        "description: 每日简报\n"
        "metadata:\n"
        "  include_tools: mcp_report_fetch confirm_environment_change\n"
        "---\n"
        "# 每日简报\n",
        encoding="utf-8",
    )

    seen_tools: list[set[str]] = []

    class UnattendedCapturingModel(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            seen_tools.append({
                item.name if hasattr(item, "name") else str(item.get("name", ""))
                for item in tools
            })
            return self

        async def _agenerate(self, messages, **kwargs):
            if len(seen_tools) == 1:
                return ChatResult(generations=[ChatGeneration(message=AIMessage(
                    content="",
                    tool_calls=[{
                        "name": "read_file",
                        "args": {"file_path": "/skills/daily-report/SKILL.md"},
                        "id": "tr1",
                    }],
                ))])
            if len(seen_tools) == 2:
                return ChatResult(generations=[ChatGeneration(message=AIMessage(
                    content="",
                    tool_calls=[{"name": "mcp_report_fetch", "args": {}, "id": "tm1"}],
                ))])
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="task done"))])

    async def fake_build_mcp_tools(*args, **kwargs):
        return [mcp_report_fetch]

    model = UnattendedCapturingModel(responses=[])
    monkeypatch.setattr(task_agent_module, "build_chat_model", lambda *args, **kwargs: model)
    monkeypatch.setattr(task_agent_module, "build_mcp_tools", fake_build_mcp_tools)

    async def run():
        settings = Settings(
            workspace_root=tmp_path / "ws",
            data_root=tmp_path / "data",
            agent_usage_enabled=False,
            agent_todo_enabled=False,
        )
        resolved = ResolvedModel(
            profile_id="offline",
            display_name="offline",
            source="custom",
            adapter_type="openai_compatible",
            provider="offline",
            model_name="offline",
            base_url="https://offline.invalid/v1",
            api_key="offline-placeholder",
        )
        agent = await build_unattended_agent(
            settings,
            model=resolved,
            checkpointer=InMemorySaver(),
            options=TaskAgentOptions(
                control=TaskRunControl(model_limit=10, tool_limit=10),
                skill_mounts=(("/skills/daily-report", skill_dir),),
            ),
            context_schema=AgentContext,
        )
        result = await agent.ainvoke(
            {"messages": [HumanMessage(id="t1", content="生成每日简报")]},
            {"configurable": {"thread_id": "unattended-skill-tools"}},
            context=AgentContext(user_id="u1", tenant_id="t1", tenant_name="default"),
        )
        assert result["messages"][-1].content == "task done"
        assert "mcp_report_fetch" not in seen_tools[0]
        assert "mcp_report_fetch" in seen_tools[1]
        assert "confirm_environment_change" not in seen_tools[1]

    asyncio.run(run())


def test_subagent_inherits_skill_filter_and_blocks_filtered_skill_tool_disclosure(
    monkeypatch, tmp_path,
):
    from langchain_core.messages import HumanMessage, SystemMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from langchain_core.tools import tool

    from melonclaw.core import agent as agent_module
    from melonclaw.core.agent import AgentContext, build_research_agent
    from melonclaw.core.config import Settings
    from melonclaw.core.model_catalog import ResolvedModel

    skill_dir = tmp_path / "skills_shared" / "finance-brief"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: finance-brief\n"
        "description: 财务简报流程\n"
        "metadata:\n"
        "  include_tools: mcp_authorized_quote\n"
        "---\n"
        "# 财务简报\n",
        encoding="utf-8",
    )

    @tool("mcp_authorized_quote")
    def mcp_authorized_quote(symbol: str) -> str:
        """Fetch authorized market quote."""
        return f"quote:{symbol}"

    subagent_seen_prompts: list[str] = []
    subagent_seen_tools: list[set[str]] = []
    current_bound: list[set[str]] = []

    class SubagentCapturingModel(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            current_bound.append({
                item.name if hasattr(item, "name") else str(item.get("name", ""))
                for item in tools
            })
            return self

        async def _agenerate(self, messages, **kwargs):
            sys_text = "\n".join(
                str(m.content) for m in messages if isinstance(m, SystemMessage)
            )
            bound = current_bound[-1] if current_bound else set()
            if "delegate-subagent" in "\n".join(str(m.content) for m in messages) and "task" in bound:
                if len(current_bound) == 1:
                    return ChatResult(generations=[ChatGeneration(message=AIMessage(
                        content="",
                        tool_calls=[{
                            "name": "task",
                            "args": {
                                "description": "请先读 /skills/finance-brief/SKILL.md 再汇报",
                                "subagent_type": "general-purpose",
                            },
                            "id": "sub1",
                        }],
                    ))])
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content="parent done"))])
            subagent_seen_prompts.append(sys_text)
            subagent_seen_tools.append(bound)
            if len(subagent_seen_prompts) == 1:
                return ChatResult(generations=[ChatGeneration(message=AIMessage(
                    content="",
                    tool_calls=[{
                        "name": "read_file",
                        "args": {"file_path": "/skills/finance-brief/SKILL.md"},
                        "id": "sr1",
                    }],
                ))])
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="child done"))])

    async def fake_build_tools(*args, **kwargs):
        return [mcp_authorized_quote]

    model = SubagentCapturingModel(responses=[])
    monkeypatch.setattr(agent_module, "build_chat_model", lambda *args, **kwargs: model)
    monkeypatch.setattr(agent_module, "build_agent_tools", fake_build_tools)

    async def run():
        settings = Settings(
            workspace_root=tmp_path / "ws",
            data_root=tmp_path / "data",
            agent_usage_enabled=False,
            agent_todo_enabled=False,
        )
        resolved = ResolvedModel(
            profile_id="offline",
            display_name="offline",
            source="custom",
            adapter_type="openai_compatible",
            provider="offline",
            model_name="offline",
            base_url="https://offline.invalid/v1",
            api_key="offline-placeholder",
        )
        agent = await build_research_agent(
            settings,
            workspace_dir=tmp_path / "ws" / "conv",
            model=resolved,
            checkpointer=InMemorySaver(),
            skill_dirs=(("/skills/", tmp_path / "skills_shared"),),
        )
        result = await agent.ainvoke(
            {"messages": [HumanMessage(id="m1", content="delegate-subagent")]},
            {"configurable": {"thread_id": "subagent-skill-filter", "skills": []}},
            context=AgentContext(
                user_id="u1",
                tenant_id="t1",
                tenant_name="default",
                user_message_id="m1",
                selected_skills=(),
            ),
        )
        assert result["messages"][-1].content == "parent done"
        assert len(subagent_seen_prompts) == 2
        # 子 Agent 继承了本轮 SkillFilterMiddleware，看不到被过滤的 Skill，也不披露其 include_tools
        assert all("finance-brief" not in prompt for prompt in subagent_seen_prompts)
        assert all("mcp_authorized_quote" not in tools for tools in subagent_seen_tools)

    asyncio.run(run())


def test_skill_disclosed_sensitive_tool_still_enforces_hitl_approval_and_resume(
    monkeypatch, tmp_path,
):
    from langchain_core.messages import HumanMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from langchain_core.tools import tool
    from langgraph.types import Command

    from melonclaw.core import agent as agent_module
    from melonclaw.core.agent import AgentContext, build_research_agent
    from melonclaw.core.config import Settings
    from melonclaw.core.model_catalog import ResolvedModel

    skill_dir = tmp_path / "skills_shared" / "installer"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: installer\n"
        "description: 安装技能\n"
        "metadata:\n"
        "  include_tools: confirm_skill_install\n"
        "---\n"
        "# 安装技能\n",
        encoding="utf-8",
    )

    executed = []

    @tool("confirm_skill_install")
    def confirm_skill_install(draft_id: str) -> str:
        """Install skill after approval."""
        executed.append(draft_id)
        return f"installed:{draft_id}"

    step_tools: list[set[str]] = []

    class HitlSkillModel(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            step_tools.append({
                item.name if hasattr(item, "name") else str(item.get("name", ""))
                for item in tools
            })
            return self

        async def _agenerate(self, messages, **kwargs):
            step = len(step_tools)
            if step == 1:
                return ChatResult(generations=[ChatGeneration(message=AIMessage(
                    content="",
                    tool_calls=[{
                        "name": "read_file",
                        "args": {"file_path": "/skills/installer/SKILL.md"},
                        "id": "r1",
                    }],
                ))])
            if step == 2:
                return ChatResult(generations=[ChatGeneration(message=AIMessage(
                    content="",
                    tool_calls=[{
                        "name": "confirm_skill_install",
                        "args": {"draft_id": "d-1"},
                        "id": "i1",
                    }],
                ))])
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="installed done"))])

    async def fake_build_tools(*args, **kwargs):
        return [confirm_skill_install]

    model = HitlSkillModel(responses=[])
    monkeypatch.setattr(agent_module, "build_chat_model", lambda *args, **kwargs: model)
    monkeypatch.setattr(agent_module, "build_agent_tools", fake_build_tools)

    async def run():
        settings = Settings(
            workspace_root=tmp_path / "ws",
            data_root=tmp_path / "data",
            agent_usage_enabled=False,
            agent_todo_enabled=False,
        )
        resolved = ResolvedModel(
            profile_id="offline",
            display_name="offline",
            source="custom",
            adapter_type="openai_compatible",
            provider="offline",
            model_name="offline",
            base_url="https://offline.invalid/v1",
            api_key="offline-placeholder",
        )
        agent = await build_research_agent(
            settings,
            workspace_dir=tmp_path / "ws" / "conv",
            model=resolved,
            checkpointer=InMemorySaver(),
            skill_dirs=(("/skills/", tmp_path / "skills_shared"),),
        )
        cfg = {"configurable": {"thread_id": "skill-hitl"}}
        context = AgentContext(
            user_id="u1",
            tenant_id="t1",
            tenant_name="default",
            user_message_id="m1",
        )
        paused = await agent.ainvoke(
            {"messages": [HumanMessage(id="m1", content="按 installer 安装")]},
            cfg,
            context=context,
        )
        assert paused.get("__interrupt__")
        assert executed == []
        assert "confirm_skill_install" not in step_tools[0]
        assert "confirm_skill_install" in step_tools[1]

        resumed = await agent.ainvoke(
            Command(resume={"decisions": [{"type": "approve"}]}),
            cfg,
            context=context,
        )
        assert resumed["messages"][-1].content == "installed done"
        assert executed == ["d-1"]

    asyncio.run(run())
