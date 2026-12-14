"""附件真实 ID 只进入出站附件索引，不改写持久消息；验证标准块、无 base64 缓存、锚点边界与恢复重验。"""

import asyncio
import dataclasses
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage, add_notification_metadata
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from PIL import Image

from melonclaw.agent import chat as agent_module
from melonclaw.agent.chat import build_research_agent
from melonclaw.core.agent_context import AgentContext
from melonclaw.core.chat_model import build_chat_model
from melonclaw.core.config import Settings
from melonclaw.core.model_catalog import ResolvedModel
from melonclaw.core.task_history import merge_text_messages
from melonclaw.core.trace_privacy import redact_data
from melonclaw.middleware.attachment_hydration import AttachmentHydrationMiddleware
from melonclaw.services.attachments import AttachmentService


def test_image_and_document_refs_have_real_ids_in_outbound_index():
    async def run():
        provider = AsyncMock(return_value={"attachments": [
            {"type": "image", "file_name": "plot.png", "attachment_id": "image-id", "mime_type": "image/png", "base64": "AA=="},
            {"type": "document", "file_name": "data.csv", "attachment_id": "document-id", "path": "/.attachments/document-id/derived/index.md"},
        ]})
        message = HumanMessage(content="分析这些附件", id="message-id")
        request = SimpleNamespace(messages=[message], override=lambda **kwargs: SimpleNamespace(**kwargs))
        handler = AsyncMock(return_value="ok")
        middleware = AttachmentHydrationMiddleware(provider, model_supports_image=True)
        assert await middleware.awrap_model_call(request, handler) == "ok"
        sent = handler.call_args.args[0].messages[0]
        assert "attachment_id=image-id" in sent.content[0]["text"]
        assert "attachment_id=document-id" in sent.content[0]["text"]
        assert sent.content[1] == {"type": "image", "base64": "AA==", "mime_type": "image/png"}
        assert message.content == "分析这些附件"
        # 标准 v1 图像块可被追踪脱敏正确遮盖
        assert "AA==" not in repr(redact_data(sent))
        # OpenAI 与 Anthropic 双协议均能正确序列化标准 v1 图像块
        for adapter, model_name in (("openai_compatible", "gpt-4o"), ("anthropic", "claude-sonnet-4-6")):
            chat = build_chat_model(ResolvedModel(
                profile_id=f"{adapter}",
                display_name=adapter,
                source="system",
                adapter_type=adapter,
                provider=adapter,
                model_name=model_name,
                base_url="https://example.invalid",
                api_key="sk-placeholder",
                input_modalities=frozenset({"text", "image"}),
            ))
            payload = chat._get_request_payload([sent])
            wire_content = payload["messages"][0]["content"]
            assert len(wire_content) == 2
            if adapter == "openai_compatible":
                assert wire_content[1]["type"] == "image_url"
                assert wire_content[1]["image_url"]["url"] == "data:image/png;base64,AA=="
            else:
                assert wire_content[1]["type"] == "image"
                assert wire_content[1]["source"] == {
                    "type": "base64",
                    "media_type": "image/png",
                    "data": "AA==",
                }
    asyncio.run(run())


def test_skips_synthetic_notification_messages_without_explicit_context_id():
    """不传 context.user_message_id 时，必须依靠通知过滤跳过摘要与媒体读盘合成消息。"""
    async def run():
        provider = AsyncMock(return_value={"attachments": [
            {"type": "document", "file_name": "spec.pdf", "attachment_id": "doc-1", "path": "/.attachments/doc-1/derived/index.md"},
        ]})
        real_id = str(uuid4())
        user_msg = HumanMessage(content="总结这份文档", id=real_id)
        summary_msg = add_notification_metadata(
            HumanMessage(content="较早对话摘要", id=f"lc_{uuid4()}"),
            source="summarization",
        )
        video_msg = add_notification_metadata(
            HumanMessage(content="video frames", id=f"lc_{uuid4()}"),
            source="read_file_media",
        )
        request = SimpleNamespace(
            messages=[user_msg, summary_msg, video_msg],
            runtime=SimpleNamespace(context=AgentContext(user_id="u1", tenant_id="t1", tenant_name="测试")),
            override=lambda **kwargs: SimpleNamespace(**kwargs),
        )
        handler = AsyncMock(return_value="ok")
        middleware = AttachmentHydrationMiddleware(provider, model_supports_image=True)
        await middleware.awrap_model_call(request, handler)
        provider.assert_awaited_once_with(real_id)
        sent_messages = handler.call_args.args[0].messages
        assert "spec.pdf" in sent_messages[0].content
        assert sent_messages[1].content == "较早对话摘要"
        assert sent_messages[2].content == "video frames"
    asyncio.run(run())


def test_missing_anchor_never_misbinds_to_unrelated_user_message():
    async def run():
        provider = AsyncMock(return_value={"attachments": [
            {"type": "document", "file_name": "secret.pdf", "attachment_id": "doc-2", "path": "/.attachments/doc-2/derived/index.md"},
        ]})
        older_msg = HumanMessage(content="较早用户消息", id=str(uuid4()))
        current_id = str(uuid4())
        ctx = AgentContext(user_id="u1", tenant_id="t1", tenant_name="测试", user_message_id=current_id)
        request = SimpleNamespace(
            messages=[older_msg],
            runtime=SimpleNamespace(context=ctx),
            override=lambda **kwargs: SimpleNamespace(**kwargs),
        )
        handler = AsyncMock(return_value="ok")
        middleware = AttachmentHydrationMiddleware(provider, model_supports_image=True)
        await middleware.awrap_model_call(request, handler)
        provider.assert_not_awaited()
        assert handler.call_args.args[0].messages[0].content == "较早用户消息"
    asyncio.run(run())


def test_merged_text_message_matches_explicit_source_id():
    async def run():
        older_id, current_id = str(uuid4()), str(uuid4())
        merged = merge_text_messages([
            HumanMessage(content="上一轮", id=older_id),
            HumanMessage(content="本轮追问", id=current_id),
        ])
        assert len(merged) == 1
        assert merged[0].id == older_id

        provider = AsyncMock(return_value={"attachments": [
            {"type": "document", "file_name": "notes.md", "attachment_id": "doc-m", "path": "/.attachments/doc-m/derived/index.md"},
        ]})
        ctx = AgentContext(user_id="u1", tenant_id="t1", tenant_name="测试", user_message_id=current_id)
        request = SimpleNamespace(
            messages=merged,
            runtime=SimpleNamespace(context=ctx),
            override=lambda **kwargs: SimpleNamespace(**kwargs),
        )
        handler = AsyncMock(return_value="ok")
        middleware = AttachmentHydrationMiddleware(provider, model_supports_image=True)
        await middleware.awrap_model_call(request, handler)
        provider.assert_awaited_once_with(current_id)
        assert "notes.md" in handler.call_args.args[0].messages[0].content
    asyncio.run(run())


def test_summarization_evicted_anchor_keeps_lightweight_notice_without_reinjecting_images():
    async def run():
        seen_include_image_bytes: list[bool] = []

        async def provider(mid: str, *, run_cache=None, include_image_bytes: bool = True):
            seen_include_image_bytes.append(include_image_bytes)
            return {"attachments": [
                {"type": "image", "file_name": "shot.png", "attachment_id": "img-1"},
                {"type": "document", "file_name": "report.pdf", "attachment_id": "doc-1", "path": "/.attachments/doc-1/derived/index.md"},
            ]}

        current_id = str(uuid4())
        summary = add_notification_metadata(HumanMessage(content="较早工具调用摘要"), source="summarization")
        ai_msg = AIMessage(content="", tool_calls=[{"id": "c1", "name": "read_file", "args": {"file_path": "/a"}}])
        tool_msg = ToolMessage(content="ok", tool_call_id="c1", name="read_file")
        ctx = AgentContext(user_id="u1", tenant_id="t1", tenant_name="测试", user_message_id=current_id)
        request = SimpleNamespace(
            messages=[summary, ai_msg, tool_msg],
            runtime=SimpleNamespace(context=ctx),
            override=lambda **kwargs: SimpleNamespace(**kwargs),
        )
        handler = AsyncMock(return_value="ok")
        middleware = AttachmentHydrationMiddleware(provider, model_supports_image=True)
        await middleware.awrap_model_call(request, handler)
        assert seen_include_image_bytes == [False]
        sent_summary = handler.call_args.args[0].messages[0]
        assert isinstance(sent_summary.content, str)
        assert "/.attachments/doc-1/derived/index.md" in sent_summary.content
        assert "shot.png" in sent_summary.content and "不再重复附带原图" in sent_summary.content
    asyncio.run(run())


def test_run_cache_stays_base64_free_and_command_resume_revalidates(tmp_path: Path, monkeypatch):
    """验证真实 AttachmentService 单轮缓存不含 base64（含 asdict），且 Command(resume=...) 重新查库。"""
    conv_id = uuid4()
    att_id = uuid4()
    msg_id = uuid4()
    ws = tmp_path / "ws"
    img_path = ws / ".attachments" / str(att_id) / "original" / "blob"
    img_path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 32), "#228844").save(img_path, format="PNG")

    repo = SimpleNamespace(
        attachment_records_for_message=AsyncMock(return_value=[{
            "id": att_id, "user_id": "alice", "project_id": None, "owner_conversation_id": conv_id,
            "original_name": "green.png", "kind": "image", "media_type": "image/png",
            "status": "attached", "parse_status": "not_required", "use_ocr": False,
        }]),
        get_conversation=AsyncMock(return_value={"id": str(conv_id), "project_id": None}),
    )
    settings = Settings(database_url="postgresql://localhost/test", data_root=tmp_path / "data", workspace_root=tmp_path)
    runtime = SimpleNamespace(
        require_ready=lambda: repo,
        settings=settings,
        conversation_workspace_dir=lambda _cid: ws,
    )
    service = AttachmentService(runtime, None)  # type: ignore[arg-type]

    @tool
    def safe_ping(text: str) -> str:
        """安全工具。"""
        return text

    @tool
    def confirm_environment_change(operation_id: str) -> str:
        """需要审批的工具。"""
        return f"confirmed:{operation_id}"

    model_calls = 0

    class ResumeLoopModel(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

        async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
            nonlocal model_calls
            model_calls += 1
            if model_calls == 1:
                msg = AIMessage(content="", tool_calls=[{"id": "c1", "name": "safe_ping", "args": {"text": "one"}}])
            elif model_calls == 2:
                msg = AIMessage(content="", tool_calls=[{"id": "c2", "name": "confirm_environment_change", "args": {"operation_id": "op-1"}}])
            else:
                msg = AIMessage(content="恢复后完成")
            return ChatResult(generations=[ChatGeneration(message=msg)])

    monkeypatch.setattr(agent_module, "build_chat_model", lambda *a, **kw: ResumeLoopModel(responses=[]))
    monkeypatch.setattr(agent_module, "build_agent_tools", AsyncMock(return_value=[safe_ping, confirm_environment_change]))

    async def run():
        resolved = ResolvedModel(
            profile_id="vis",
            display_name="Vis",
            source="system",
            adapter_type="openai_compatible",
            provider="openai",
            model_name="gpt-4o",
            base_url="https://example.invalid",
            api_key="sk-placeholder",
            input_modalities=frozenset({"text", "image"}),
        )
        built = await build_research_agent(
            settings,
            checkpointer=InMemorySaver(),
            workspace_dir=ws,
            model=resolved,
            attachment_hydration_provider=service.hydration_provider,
        )
        agent = built.graph
        config = {"configurable": {"thread_id": "resume-cache-test"}}
        ctx1 = AgentContext(user_id="alice", tenant_id="system", tenant_name="系统", user_message_id=str(msg_id))
        await agent.ainvoke(
            {"messages": [{"id": str(msg_id), "role": "user", "content": "看图并操作"}]},
            config=config,
            context=ctx1,
        )
        # 审批前经历 2 次模型调用，但数据库只查 1 次，且 AgentContext（含 asdict）不含 base64
        assert model_calls == 2
        assert repo.attachment_records_for_message.await_count == 1
        assert repo.get_conversation.await_count == 1
        as_dict = dataclasses.asdict(ctx1)
        cached_entries = as_dict["attachment_hydration_cache"][str(msg_id)]
        assert cached_entries and all("base64" not in entry for entry in cached_entries)
        assert "iVBOR" not in repr(as_dict)
        assert "data:image/" not in repr(as_dict)

        # 真实 Command(resume=...) 恢复时创建新 AgentContext，应重新查库核验附件状态
        ctx2 = AgentContext(user_id="alice", tenant_id="system", tenant_name="系统", user_message_id=str(msg_id))
        resumed = await agent.ainvoke(
            Command(resume={"decisions": [{"type": "approve"}]}),
            config=config,
            context=ctx2,
        )
        assert model_calls == 3
        assert repo.attachment_records_for_message.await_count == 2
        assert "恢复后完成" in str(resumed["messages"][-1].content)
    asyncio.run(run())


def test_hydration_provider_ignores_non_uuid_and_dedups_workspace_queries(tmp_path: Path):
    async def run():
        conv_id = uuid4()
        att_a, att_b = uuid4(), uuid4()
        ws = tmp_path / "ws"
        for att_id in (att_a, att_b):
            derived = ws / ".attachments" / str(att_id) / "derived"
            derived.mkdir(parents=True, exist_ok=True)
            (derived / "index.md").write_text("# doc\n", encoding="utf-8")

        repo = SimpleNamespace(
            attachment_records_for_message=AsyncMock(return_value=[
                {
                    "id": att_a, "user_id": "u1", "project_id": None, "owner_conversation_id": conv_id,
                    "original_name": "a.txt", "kind": "text", "media_type": "text/plain",
                    "status": "attached", "parse_status": "processed", "use_ocr": False,
                },
                {
                    "id": att_b, "user_id": "u1", "project_id": None, "owner_conversation_id": conv_id,
                    "original_name": "b.txt", "kind": "text", "media_type": "text/plain",
                    "status": "attached", "parse_status": "processed", "use_ocr": False,
                },
            ]),
            get_conversation=AsyncMock(return_value={"id": str(conv_id), "project_id": None}),
        )
        runtime = SimpleNamespace(
            require_ready=lambda: repo,
            settings=SimpleNamespace(),
            conversation_workspace_dir=lambda _cid: ws,
        )
        service = AttachmentService(runtime, None)  # type: ignore[arg-type]

        # 非 UUID 消息 ID（例如 langchain-core 1.9 自动生成的 lc_<uuid4>）安全返回空且不查库
        assert await service.hydration_provider(f"lc_{uuid4()}") == {"attachments": []}
        assert await service.hydration_provider("not-a-uuid") == {"attachments": []}
        assert repo.attachment_records_for_message.await_count == 0

        # 同消息多个附件归属同一会话工作区时，只查询一次会话工作区
        result = await service.hydration_provider(str(uuid4()))
        assert len(result["attachments"]) == 2
        assert repo.get_conversation.await_count == 1
    asyncio.run(run())
