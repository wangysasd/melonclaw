"""Anthropic 多轮协议修复、请求级 turn-note、显式 Skill 过滤与错误映射回归测试。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import anthropic
import httpx
import pytest
from deepagents import create_deep_agent
from langchain.agents.middleware.types import ModelRequest
from langchain_core.exceptions import ModelRefusalError
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from melonclaw.agent import chat as agent_module
from melonclaw.agent.chat import build_research_agent
from melonclaw.core.agent_context import AgentContext
from melonclaw.core.agent_errors import (
    execution_error_code,
    execution_error_message,
    retry_transient_model_error,
)
from melonclaw.core.chat_model import (
    ModelInvocationError,
    ProviderChatAnthropic,
    ProviderChatOpenAI,
    build_chat_model,
)
from melonclaw.core.config import Settings
from melonclaw.core.model_catalog import ResolvedModel
from melonclaw.middleware.attachment_hydration import AttachmentHydrationMiddleware
from melonclaw.middleware.skill_filter import SkillFilterMiddleware
from melonclaw.middleware.turn_note import KnowledgeTurnNoteMiddleware, is_turn_note
from melonclaw.services.execution_models import resolve_selected_skills, with_selected_skills
from melonclaw.services.knowledge_search import knowledge_turn_notice


def _anthropic_response(
    *,
    text: str = "收到。",
    tool_uses: list[dict] | None = None,
    stop_reason: str = "end_turn",
    model: str = "glm-4.5-air",
) -> httpx.Response:
    content: list[dict] = []
    if text:
        content.append({"type": "text", "text": text})
    for call in tool_uses or []:
        content.append({"type": "tool_use", "id": call["id"], "name": call["name"], "input": call["input"]})
    return httpx.Response(
        200,
        json={
            "id": f"msg_{uuid4().hex[:8]}",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": content,
            "stop_reason": "tool_use" if tool_uses else stop_reason,
            "stop_sequence": None,
            "usage": {"input_tokens": 120, "output_tokens": 16},
        },
    )


def _openai_response(text: str = "来自 OpenAI 协议的回复。") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": f"chatcmpl_{uuid4().hex[:8]}",
            "object": "chat.completion",
            "model": "deepseek-chat",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": text},
                }
            ],
            "usage": {"prompt_tokens": 80, "completion_tokens": 12, "total_tokens": 92},
        },
    )


def _resolved_model(adapter_type: str, model_name: str) -> ResolvedModel:
    return ResolvedModel(
        profile_id=f"test:{model_name}",
        provider="zhipu" if adapter_type == "anthropic" else "deepseek",
        model_name=model_name,
        display_name=model_name,
        source="global",
        adapter_type=adapter_type,
        base_url="https://offline.invalid/anthropic" if adapter_type == "anthropic" else "https://offline.invalid/v1",
        api_key="offline-placeholder",
        context_window=64000,
    )


def _system_text(payload: dict) -> str:
    system = payload.get("system")
    if isinstance(system, str):
        return system
    if isinstance(system, list):
        return "\n".join(str(block.get("text", "")) if isinstance(block, dict) else str(block) for block in system)
    return ""


def _write_skill(root: Path, name: str, description: str, body: str) -> None:
    directory = root / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\n{body}\n",
        encoding="utf-8",
    )


def test_anthropic_multiturn_changing_knowledge_leaves_no_system_message_in_checkpoint(
    monkeypatch, tmp_path
):
    payloads: list[dict] = []

    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        payloads.append(body)
        return _anthropic_response(text=f"第 {len(payloads)} 轮完成。")

    resolved = _resolved_model("anthropic", "glm-4.5-air")
    monkeypatch.setattr(agent_module, "build_agent_tools", AsyncMock(return_value=[]))

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            chat_model = build_chat_model(resolved)
            chat_model._async_client = anthropic.AsyncAnthropic(
                api_key="offline-placeholder",
                base_url="https://offline.invalid/anthropic",
                http_client=client,
                max_retries=0,
            )
            monkeypatch.setattr(agent_module, "build_chat_model", lambda *a, **kw: chat_model)
            checkpointer = InMemorySaver()
            built = await build_research_agent(
                Settings(database_url="postgresql://localhost/test", data_root=tmp_path, workspace_root=tmp_path),
                checkpointer=checkpointer,
                workspace_dir=tmp_path / "ws",
                model=resolved,
            )
            agent = built.graph
            config = {"configurable": {"thread_id": "anthropic-3-turns"}}
            kb_a, kb_b, kb_c = str(uuid4()), str(uuid4()), str(uuid4())
            turns = [
                ("u1", "第一轮查 A 和 B", (kb_a, kb_b), [
                    {"id": kb_a, "name": "财报库A", "description": "A 描述", "mode_label": "向量知识库"},
                    {"id": kb_b, "name": "研报库B", "description": "B 描述", "mode_label": "向量知识库"},
                ]),
                ("u2", "第二轮改查 A 和 C", (kb_a, kb_c), [
                    {"id": kb_a, "name": "财报库A", "description": "A 描述", "mode_label": "向量知识库"},
                    {"id": kb_c, "name": "纪要库C", "description": "C 描述", "mode_label": "向量知识库"},
                ]),
                ("u3", "第三轮不选知识库", (), []),
            ]
            for uid, text, kb_ids, described in turns:
                ctx = AgentContext(
                    user_id="alice",
                    tenant_id="system",
                    tenant_name="系统",
                    user_message_id=uid,
                    knowledge_base_ids=kb_ids,
                    knowledge_turn_note=knowledge_turn_notice(described),
                )
                await agent.ainvoke(
                    {"messages": [{"id": uid, "role": "user", "content": text}]},
                    config=config,
                    context=ctx,
                )

            assert len(payloads) == 3
            # 每轮仅包含当轮知识库提示，上一轮选择不残留；精简知识库规范仅在选库轮次按需注入
            from melonclaw.core.prompts import KNOWLEDGE_GUIDANCE

            def _messages_text(payload: dict) -> str:
                chunks = []
                for msg in payload["messages"]:
                    content = msg.get("content", "")
                    if isinstance(content, list):
                        chunks.extend(
                            part.get("text", "") if isinstance(part, dict) else str(part)
                            for part in content
                        )
                    else:
                        chunks.append(str(content))
                return "\n".join(chunks)

            p1, p2, p3 = (_messages_text(p) for p in payloads)
            assert "财报库A" in p1 and "研报库B" in p1 and KNOWLEDGE_GUIDANCE in p1
            assert "财报库A" in p2 and "纪要库C" in p2 and "研报库B" not in p2 and KNOWLEDGE_GUIDANCE in p2
            assert "未选择" in p3 and "财报库A" not in p3 and "纪要库C" not in p3 and KNOWLEDGE_GUIDANCE not in p3

            # Checkpoint 历史中不得出现任何 SystemMessage 或瞬态 turn-note
            snapshot = await agent.aget_state(config)
            stored = snapshot.values["messages"]
            assert not any(isinstance(m, SystemMessage) for m in stored)
            assert not any(is_turn_note(m) for m in stored)
            assert [m.content for m in stored if isinstance(m, HumanMessage)] == [
                "第一轮查 A 和 B",
                "第二轮改查 A 和 C",
                "第三轮不选知识库",
            ]

    asyncio.run(run())


def test_protocol_switch_openai_to_anthropic_on_same_checkpoint(monkeypatch, tmp_path):
    anthropic_payloads: list[dict] = []

    def respond_openai(request: httpx.Request) -> httpx.Response:
        return _openai_response("DeepSeek 回复。")

    def respond_anthropic(request: httpx.Request) -> httpx.Response:
        anthropic_payloads.append(json.loads(request.content))
        return _anthropic_response(text="切换 Anthropic 后成功。")

    monkeypatch.setattr(agent_module, "build_agent_tools", AsyncMock(return_value=[]))
    openai_resolved = _resolved_model("openai_compatible", "deepseek-chat")
    anthropic_resolved = _resolved_model("anthropic", "glm-4.5-air")

    async def run():
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(respond_openai)) as openai_client,
            httpx.AsyncClient(transport=httpx.MockTransport(respond_anthropic)) as anthropic_client,
        ):
            openai_model = ProviderChatOpenAI(
                model="deepseek-chat",
                api_key="offline-placeholder",
                base_url="https://offline.invalid/v1",
                http_async_client=openai_client,
                max_retries=0,
            )
            anthropic_model = build_chat_model(anthropic_resolved)
            anthropic_model._async_client = anthropic.AsyncAnthropic(
                api_key="offline-placeholder",
                base_url="https://offline.invalid/anthropic",
                http_client=anthropic_client,
                max_retries=0,
            )
            checkpointer = InMemorySaver()
            config = {"configurable": {"thread_id": "switch-protocol"}}

            monkeypatch.setattr(agent_module, "build_chat_model", lambda *a, **kw: openai_model)
            built_openai_agent = await build_research_agent(
                Settings(database_url="postgresql://localhost/test", data_root=tmp_path, workspace_root=tmp_path),
                checkpointer=checkpointer,
                workspace_dir=tmp_path / "ws",
                model=openai_resolved,
            )
            openai_agent = built_openai_agent.graph
            for idx in (1, 2):
                await openai_agent.ainvoke(
                    {"messages": [{"id": f"o{idx}", "role": "user", "content": f"OpenAI 第 {idx} 轮"}]},
                    config=config,
                    context=AgentContext(
                        user_id="alice",
                        tenant_id="system",
                        tenant_name="系统",
                        user_message_id=f"o{idx}",
                        knowledge_turn_note=knowledge_turn_notice([]),
                    ),
                )

            monkeypatch.setattr(agent_module, "build_chat_model", lambda *a, **kw: anthropic_model)
            built_anthropic_agent = await build_research_agent(
                Settings(database_url="postgresql://localhost/test", data_root=tmp_path, workspace_root=tmp_path),
                checkpointer=checkpointer,
                workspace_dir=tmp_path / "ws",
                model=anthropic_resolved,
            )
            anthropic_agent = built_anthropic_agent.graph
            result = await anthropic_agent.ainvoke(
                {"messages": [{"id": "a3", "role": "user", "content": "切到 Anthropic 对话"}]},
                config=config,
                context=AgentContext(
                    user_id="alice",
                    tenant_id="system",
                    tenant_name="系统",
                    user_message_id="a3",
                    knowledge_turn_note=knowledge_turn_notice([]),
                ),
            )
            assert "切换 Anthropic 后成功" in str(result["messages"][-1].content)
            assert len(anthropic_payloads) == 1
            snapshot = await anthropic_agent.aget_state(config)
            assert not any(isinstance(m, SystemMessage) for m in snapshot.values["messages"])

    asyncio.run(run())


def test_explicit_skill_filters_index_reads_progressively_and_refreshes_new_skill(
    monkeypatch, tmp_path
):
    skills_root = tmp_path / "skills_shared"
    _write_skill(skills_root, "skill-x", "处理 X 任务", "# Skill X\nSECRET_BODY_X_ONLY_VIA_READ_FILE")
    _write_skill(skills_root, "skill-y", "处理 Y 任务", "# Skill Y\nSECRET_BODY_Y_ONLY_VIA_READ_FILE")

    payloads: list[dict] = []

    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        payloads.append(body)
        if len(payloads) == 1:
            return _anthropic_response(
                text="",
                tool_uses=[{"id": "call_read_x", "name": "read_file", "input": {"file_path": "/skills/skill-x/SKILL.md"}}],
            )
        return _anthropic_response(text=f"回复 #{len(payloads)}")

    resolved = _resolved_model("anthropic", "glm-4.5-air")
    monkeypatch.setattr(agent_module, "build_agent_tools", AsyncMock(return_value=[]))

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            chat_model = build_chat_model(resolved)
            chat_model._async_client = anthropic.AsyncAnthropic(
                api_key="offline-placeholder",
                base_url="https://offline.invalid/anthropic",
                http_client=client,
                max_retries=0,
            )
            monkeypatch.setattr(agent_module, "build_chat_model", lambda *a, **kw: chat_model)
            checkpointer = InMemorySaver()
            built = await build_research_agent(
                Settings(database_url="postgresql://localhost/test", data_root=tmp_path, workspace_root=tmp_path),
                checkpointer=checkpointer,
                workspace_dir=tmp_path / "ws",
                model=resolved,
                skill_dirs=(("/skills/", skills_root),),
                immutable_skills=False,
            )
            agent = built.graph
            base_config = {"configurable": {"thread_id": "skill-filter-thread"}}

            # 第 1 轮：显式选 skill-x（包含工具循环 read_file）
            await agent.ainvoke(
                {"messages": [{"id": "s1", "role": "user", "content": "用 X"}]},
                config=with_selected_skills(base_config, ("skill-x",)),
                context=AgentContext(
                    user_id="alice", tenant_id="system", tenant_name="系统",
                    user_message_id="s1", knowledge_turn_note=knowledge_turn_notice([]),
                ),
            )
            # 第 1 轮发生了 2 次模型调用：首次发 read_file，二次收到全文后回答
            assert len(payloads) == 2
            for call_payload in payloads[:2]:
                sys_text = _system_text(call_payload)
                assert "**skill-x**" in sys_text
                assert "**skill-y**" not in sys_text
                assert "SECRET_BODY_X_ONLY_VIA_READ_FILE" not in sys_text
                assert "SECRET_BODY_Y_ONLY_VIA_READ_FILE" not in sys_text
            # 第二次调用中通过 tool_result 拿到了 SKILL.md 全文
            assert "SECRET_BODY_X_ONLY_VIA_READ_FILE" in json.dumps(payloads[1]["messages"], ensure_ascii=False)

            # 第 2 轮：不选 Skill，目录自动恢复完整
            await agent.ainvoke(
                {"messages": [{"id": "s2", "role": "user", "content": "普通问答"}]},
                config=base_config,
                context=AgentContext(
                    user_id="alice", tenant_id="system", tenant_name="系统",
                    user_message_id="s2", knowledge_turn_note=knowledge_turn_notice([]),
                ),
            )
            sys_turn2 = _system_text(payloads[2])
            assert "**skill-x**" in sys_turn2 and "**skill-y**" in sys_turn2

            # 第 3 轮：改选 skill-y，只剩 Y
            await agent.ainvoke(
                {"messages": [{"id": "s3", "role": "user", "content": "改用 Y"}]},
                config=with_selected_skills(base_config, ("skill-y",)),
                context=AgentContext(
                    user_id="alice", tenant_id="system", tenant_name="系统",
                    user_message_id="s3", knowledge_turn_note=knowledge_turn_notice([]),
                ),
            )
            sys_turn3 = _system_text(payloads[3])
            assert "**skill-y**" in sys_turn3 and "**skill-x**" not in sys_turn3

            # 中途新增 skill-z：下一轮目录自动出现 skill-z
            _write_skill(skills_root, "skill-z", "新增 Z 能力", "# Skill Z\nBODY_Z")
            await agent.ainvoke(
                {"messages": [{"id": "s4", "role": "user", "content": "看看新技能"}]},
                config=base_config,
                context=AgentContext(
                    user_id="alice", tenant_id="system", tenant_name="系统",
                    user_message_id="s4", knowledge_turn_note=knowledge_turn_notice([]),
                ),
            )
            sys_turn4 = _system_text(payloads[4])
            assert "**skill-x**" in sys_turn4 and "**skill-y**" in sys_turn4 and "**skill-z**" in sys_turn4

            # 检查 TodoListMiddleware 没有双份（write_todos 只出现一次）
            tool_names = [t["name"] for t in payloads[0].get("tools", [])]
            assert tool_names.count("write_todos") == 1

            # 检查 checkpoint 中没有 per-turn SystemMessage，且 skills_metadata 保持完整
            snapshot = await agent.aget_state(base_config)
            assert not any(isinstance(m, SystemMessage) for m in snapshot.values["messages"])
            assert {item["name"] for item in snapshot.values["skills_metadata"]} == {"skill-x", "skill-y", "skill-z"}

    asyncio.run(run())


def test_tool_loop_dedup_turn_note_and_attachment_hydration_order(monkeypatch, tmp_path):
    """多次工具循环中 turn-note 存在且只有一份，且不干扰附件挂载。"""
    captured_requests: list[list] = []

    @tool
    def echo_tool(text: str) -> str:
        """Echo input."""
        return f"echo:{text}"

    class LoopModel(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

        async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
            captured_requests.append(list(messages))
            call_num = len(captured_requests)
            if call_num == 1:
                msg = AIMessage(content="", tool_calls=[{"id": "c1", "name": "echo_tool", "args": {"text": "one"}}])
            elif call_num == 2:
                msg = AIMessage(content="", tool_calls=[{"id": "c2", "name": "echo_tool", "args": {"text": "two"}}])
            else:
                msg = AIMessage(content="全部完成。")
            return ChatResult(generations=[ChatGeneration(message=msg)])

    hydrate_calls = 0

    async def hydrate(user_message_id: str) -> dict:
        nonlocal hydrate_calls
        hydrate_calls += 1
        assert user_message_id == "u-attach"
        return {
            "attachments": [
                {"attachment_id": "att-1", "type": "text", "file_name": "report.txt", "path": "/.attachments/report.txt"}
            ]
        }

    model = LoopModel(responses=[])
    resolved = _resolved_model("openai_compatible", "deepseek-chat")
    monkeypatch.setattr(agent_module, "build_chat_model", lambda *a, **kw: model)
    monkeypatch.setattr(agent_module, "build_agent_tools", AsyncMock(return_value=[echo_tool]))

    async def run():
        built = await build_research_agent(
            Settings(database_url="postgresql://localhost/test", data_root=tmp_path, workspace_root=tmp_path),
            checkpointer=InMemorySaver(),
            workspace_dir=tmp_path / "ws",
            model=resolved,
            attachment_hydration_provider=hydrate,
        )
        agent = built.graph
        config = {"configurable": {"thread_id": "loop-dedup"}}
        ctx = AgentContext(
            user_id="alice",
            tenant_id="system",
            tenant_name="系统",
            user_message_id="u-attach",
            knowledge_turn_note="本轮选了知识库 A。",
        )
        await agent.ainvoke(
            {"messages": [{"id": "u-attach", "role": "user", "content": "读取附件并执行两次工具"}]},
            config=config,
            context=ctx,
        )
        assert len(captured_requests) == 3
        assert hydrate_calls == 1
        for call_messages in captured_requests:
            notes = [m for m in call_messages if is_turn_note(m)]
            assert len(notes) == 1
            assert "本轮选了知识库 A。" in str(notes[0].content)
            # 附件成功挂载到了真实用户消息上
            user_msg = next(m for m in call_messages if isinstance(m, HumanMessage) and m.id == "u-attach")
            assert "report.txt" in str(user_msg.content)

    asyncio.run(run())


def test_attachment_hydration_skips_turn_note_even_if_present():
    """防御性测试：即使消息尾已带 turn-note，AttachmentHydrationMiddleware 仍命中真实用户消息。"""
    seen_ids: list[str] = []

    async def provider(mid: str) -> dict:
        seen_ids.append(mid)
        return {"attachments": [{"attachment_id": "a1", "type": "text", "file_name": "a.md", "path": "/.attachments/a.md"}]}

    mw = AttachmentHydrationMiddleware(provider, model_supports_image=False)
    turn_note_mw = KnowledgeTurnNoteMiddleware()

    async def run():
        req = ModelRequest(
            model=FakeMessagesListChatModel(responses=[]),
            tools=[],
            messages=[
                HumanMessage(id="real-u1", content="你好"),
                HumanMessage(content="本轮知识库", additional_kwargs={"_turn_note": True}),
            ],
            state={},
            runtime=SimpleNamespace(context=AgentContext(user_id="u", tenant_id="t", tenant_name="t", user_message_id="real-u1", knowledge_turn_note="本轮知识库")),
        )
        captured: list = []

        async def capture(r):
            captured.append(r)
            return SimpleNamespace(result=[])

        await mw.awrap_model_call(req, lambda r: turn_note_mw.awrap_model_call(r, capture))
        assert seen_ids == ["real-u1"]
        assert len([m for m in captured[0].messages if is_turn_note(m)]) == 1
        assert "a.md" in str(captured[0].messages[0].content)

    asyncio.run(run())


def test_resume_deleted_skill_filters_to_empty_without_deadlock():
    """方案一：恢复时若原选定 Skill 已删除/停用，不抛 409，过滤为空目录以正常收尾解锁。"""
    refs = [{"id": "global:skill-b", "name": "skill-b", "scope": "global"}]
    assert resolve_selected_skills("global:skill-a", refs, resuming=False) == ()
    assert resolve_selected_skills("global:skill-a", refs, resuming=True) == ("skill-a",)
    assert resolve_selected_skills("global:skill-b", refs, resuming=True) == ("skill-b",)
    assert resolve_selected_skills(None, refs, resuming=True) is None

    mw = SkillFilterMiddleware()
    captured: list = []

    async def capture(r):
        captured.append(r)
        return SimpleNamespace(result=[])

    req = ModelRequest(
        model=FakeMessagesListChatModel(responses=[]),
        tools=[],
        messages=[HumanMessage(content="恢复")],
        state={"skills_metadata": [{"name": "skill-b", "description": "B", "path": "/skills/skill-b/SKILL.md"}]},
        runtime=SimpleNamespace(
            context=AgentContext(
                user_id="u", tenant_id="t", tenant_name="t",
                selected_skills=("skill-a",),
            )
        ),
    )
    asyncio.run(mw.awrap_model_call(req, capture))
    assert captured[0].state["skills_metadata"] == []
    # 原 state 未被就地污染
    assert len(req.state["skills_metadata"]) == 1


def test_model_refusal_and_anthropic_error_codes_and_retries():
    class RefusingModel(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

        async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
            refusal_msg = AIMessage(
                content=[{"type": "refusal", "refusal": "I cannot comply with that request."}],
                response_metadata={"stop_reason": "refusal"},
            )
            return ChatResult(generations=[ChatGeneration(message=refusal_msg)])

    async def run_refusal():
        agent = create_deep_agent(model=RefusingModel(responses=[]))
        with pytest.raises(ModelRefusalError) as caught:
            await agent.ainvoke({"messages": [HumanMessage(content="test refusal")]})
        assert execution_error_code(caught.value) == "model_refusal"
        assert "拒绝" in (execution_error_message("model_refusal") or "")

    asyncio.run(run_refusal())

    # Anthropic 消息格式错误映射到专属错误码且不被 ProviderChatAnthropic 吞掉
    format_err = ValueError("Received multiple non-consecutive system messages.")
    assert execution_error_code(format_err) == "anthropic_message_format_error"
    assert "Anthropic" in (execution_error_message("anthropic_message_format_error") or "")

    async def run_anthropic_errors():
        req = httpx.Request("POST", "https://offline.invalid/anthropic/v1/messages")
        # 1. 格式错误原样抛出
        model = ProviderChatAnthropic(model="glm-4.5-air", api_key="offline-placeholder", max_retries=0)
        with pytest.raises(ValueError, match="non-consecutive system messages"):
            await model._agenerate([
                SystemMessage(content="s1"),
                HumanMessage(content="h1"),
                SystemMessage(content="s2"),
                HumanMessage(content="h2"),
            ])

        # 2. Anthropic SDK 异常被包装为 ModelInvocationError 并正确分类重试
        conn_err = anthropic.APIConnectionError(request=req)
        wrapped = ModelInvocationError("safe")
        wrapped.__cause__ = conn_err
        assert execution_error_code(wrapped) == "model_execution_failed"
        assert retry_transient_model_error(wrapped) is True

        partial = ModelInvocationError("safe", partial_output=True)
        partial.__cause__ = conn_err
        assert retry_transient_model_error(partial) is False

        for status in (400, 401, 403, 429, 500, 502, 503, 504):
            api_err = anthropic.APIStatusError("safe", response=httpx.Response(status, request=req), body=None)
            assert retry_transient_model_error(api_err) == (status in {429, 500, 502, 503, 504})

    asyncio.run(run_anthropic_errors())
