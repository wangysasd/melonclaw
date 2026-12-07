"""模型边界应保留错误归属，取消不能被转换成模型失败。"""
import asyncio
from unittest.mock import AsyncMock

import pytest
from langchain_openai import ChatOpenAI

from melonclaw.core.chat_model import ModelInvocationError, ProviderChatOpenAI


def test_model_failure_has_explicit_origin(monkeypatch):
    cause = ValueError("invalid provider response")
    monkeypatch.setattr(ChatOpenAI, "_agenerate", AsyncMock(side_effect=cause))
    model = ProviderChatOpenAI(model="test", api_key="test-placeholder")
    with pytest.raises(ModelInvocationError) as caught:
        asyncio.run(model._agenerate([]))
    assert caught.value.__cause__ is cause


def test_model_cancel_is_not_failure(monkeypatch):
    monkeypatch.setattr(ChatOpenAI, "_agenerate", AsyncMock(side_effect=asyncio.CancelledError))
    model = ProviderChatOpenAI(model="test", api_key="test-placeholder")
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(model._agenerate([]))


def test_context_overflow_remains_visible_to_official_summary(monkeypatch):
    from langchain_core.exceptions import ContextOverflowError
    error = ContextOverflowError('too long')
    monkeypatch.setattr(ChatOpenAI, '_agenerate', AsyncMock(side_effect=error))
    model = ProviderChatOpenAI(model='test', api_key='test-placeholder')
    with pytest.raises(ContextOverflowError):
        asyncio.run(model._agenerate([]))


def test_stream_failure_marks_partial_output_and_does_not_expose_provider_error(monkeypatch):
    import httpx
    import openai
    from langchain_core.messages import AIMessageChunk
    from langchain_core.outputs import ChatGenerationChunk

    from melonclaw.core.agent_errors import retry_transient_model_error

    async def fail(self, *args, **kwargs):
        yield ChatGenerationChunk(message=AIMessageChunk(content='visible'))
        raise openai.APIConnectionError(message='sensitive-provider-response', request=httpx.Request('POST', 'https://offline.invalid'))

    monkeypatch.setattr(ChatOpenAI, '_astream', fail)
    async def run():
        model = ProviderChatOpenAI(model='test', api_key='test-placeholder')
        with pytest.raises(ModelInvocationError) as caught:
            async for _ in model._astream([]):
                pass
        assert caught.value.partial_output
        assert not retry_transient_model_error(caught.value)
        assert 'sensitive-provider-response' not in str(caught.value)
    asyncio.run(run())


def test_model_invalid_request_and_refusal_passthrough_are_sanitized(monkeypatch):
    from langchain_anthropic import ChatAnthropic
    from langchain_core.exceptions import ModelInvalidRequestError, ModelRefusalError
    from langchain_core.messages import AIMessageChunk
    from langchain_core.outputs import ChatGenerationChunk

    from melonclaw.core.agent_controls import _format_recoverable_tool_error
    from melonclaw.core.agent_errors import execution_error_code, retry_transient_model_error
    from melonclaw.core.chat_model import ProviderChatAnthropic

    raw_error = ModelInvalidRequestError("raw-secret-provider-body")
    monkeypatch.setattr(ChatOpenAI, "_agenerate", AsyncMock(side_effect=raw_error))
    monkeypatch.setattr(ChatAnthropic, "_agenerate", AsyncMock(side_effect=raw_error))

    for model in (
        ProviderChatOpenAI(model="test", api_key="test-placeholder"),
        ProviderChatAnthropic(model="claude-test", api_key="test-placeholder"),
    ):
        with pytest.raises(ModelInvalidRequestError) as caught:
            asyncio.run(model._agenerate([]))
        # 切断异常链，确保原始供应商错误正文不会随 __cause__ 泄露到外部日志/追踪
        assert caught.value.__cause__ is None
        assert "raw-secret-provider-body" not in str(caught.value)
        assert execution_error_code(caught.value) == "model_execution_failed"
        assert retry_transient_model_error(caught.value) is False
        assert _format_recoverable_tool_error(caught.value, None) is None

    # 流式无输出前透传脱敏 ModelInvalidRequestError，输出后转 partial_output ModelInvocationError
    async def fail_before_output(self, *args, **kwargs):
        if False:
            yield None
        raise raw_error

    async def fail_after_output(self, *args, **kwargs):
        yield ChatGenerationChunk(message=AIMessageChunk(content="partial"))
        raise raw_error

    for base_cls, model in (
        (ChatOpenAI, ProviderChatOpenAI(model="test", api_key="test-placeholder")),
        (ChatAnthropic, ProviderChatAnthropic(model="claude-test", api_key="test-placeholder")),
    ):
        monkeypatch.setattr(base_cls, "_astream", fail_before_output)
        with pytest.raises(ModelInvalidRequestError) as caught:
            async def drain_before():
                async for _ in model._astream([]):
                    pass
            asyncio.run(drain_before())
        assert "raw-secret-provider-body" not in str(caught.value)

        monkeypatch.setattr(base_cls, "_astream", fail_after_output)
        with pytest.raises(ModelInvocationError) as partial_caught:
            async def drain_after():
                async for _ in model._astream([]):
                    pass
            asyncio.run(drain_after())
        assert partial_caught.value.partial_output is True

    # OpenAI 路径同样透传 ModelRefusalError
    refusal = ModelRefusalError("refused")
    monkeypatch.setattr(ChatOpenAI, "_agenerate", AsyncMock(side_effect=refusal))
    openai_model = ProviderChatOpenAI(model="test", api_key="test-placeholder")
    with pytest.raises(ModelRefusalError) as refused:
        asyncio.run(openai_model._agenerate([]))
    assert execution_error_code(refused.value) == "model_refusal"


def test_build_chat_model_declares_explicit_modalities_for_unsupported_content():
    from deepagents.middleware.unsupported_content import UnsupportedContentMiddleware
    from langchain_core.messages import HumanMessage, ToolMessage

    from melonclaw.core.chat_model import build_chat_model
    from melonclaw.core.model_catalog import ResolvedModel

    openai_vision = build_chat_model(ResolvedModel(
        profile_id="custom:oai-v",
        display_name="OAI Vision",
        source="system",
        adapter_type="openai_compatible",
        provider="openai",
        model_name="gpt-4o",
        base_url="https://example.invalid",
        api_key="sk-placeholder",
        input_modalities=frozenset({"text", "image"}),
    ))
    assert openai_vision.profile["image_inputs"] is True
    assert openai_vision.profile["pdf_inputs"] is False
    assert openai_vision.profile["audio_inputs"] is False
    assert openai_vision.profile["video_inputs"] is False
    assert openai_vision.profile["image_tool_message"] is False
    assert openai_vision.profile["pdf_tool_message"] is False

    anthropic_vision = build_chat_model(ResolvedModel(
        profile_id="custom:ant-v",
        display_name="Anthropic Vision",
        source="system",
        adapter_type="anthropic",
        provider="anthropic",
        model_name="claude-sonnet-4-6",
        base_url="https://example.invalid",
        api_key="sk-placeholder",
        input_modalities=frozenset({"text", "image", "file"}),
    ))
    assert anthropic_vision.profile["image_inputs"] is True
    assert anthropic_vision.profile["pdf_inputs"] is True
    assert anthropic_vision.profile["audio_inputs"] is False
    assert anthropic_vision.profile["video_inputs"] is False
    assert anthropic_vision.profile["image_tool_message"] is True
    assert anthropic_vision.profile["pdf_tool_message"] is True

    uc = UnsupportedContentMiddleware()
    user_img = HumanMessage(content=[{"type": "image", "base64": "AA==", "mime_type": "image/png"}])
    tool_img = ToolMessage(
        content=[{"type": "image", "base64": "AA==", "mime_type": "image/png"}],
        tool_call_id="call-1",
        name="read_file",
        additional_kwargs={"read_file_path": "/chart.png"},
    )
    tool_audio = ToolMessage(
        content=[{"type": "audio", "base64": "AA==", "mime_type": "audio/wav"}],
        tool_call_id="call-2",
        name="read_file",
        additional_kwargs={"read_file_path": "/clip.wav"},
    )
    # OpenAI Chat Completions 保留用户图片，但拦截 ToolMessage 图片与音频
    assert uc._filter_message(user_img, model=openai_vision) is user_img
    assert uc._filter_message(tool_img, model=openai_vision).content[0]["type"] == "text"
    assert uc._filter_message(tool_audio, model=openai_vision).content[0]["type"] == "text"
    # Anthropic 保留用户图片与 ToolMessage 图片，但拦截未声明的音频
    assert uc._filter_message(user_img, model=anthropic_vision) is user_img
    assert uc._filter_message(tool_img, model=anthropic_vision) is tool_img
    assert uc._filter_message(tool_audio, model=anthropic_vision).content[0]["type"] == "text"


def test_openai_compatible_factory_pins_chat_completions_for_responses_preferred_models():
    from langchain_core.messages import AIMessage, HumanMessage

    from melonclaw.core.chat_model import build_chat_model
    from melonclaw.core.model_catalog import ResolvedModel

    img_msg = HumanMessage(content=[
        {"type": "text", "text": "看图"},
        {"type": "image", "base64": "AA==", "mime_type": "image/png"},
    ])
    ai_msg = AIMessage(content="收到", additional_kwargs={"reasoning_details": [{"text": "step"}]})
    for mode in ("openai", "reasoning_content", "reasoning_details", "think_tags"):
        extra = {} if mode == "openai" else {"_melonclaw": {"reasoning_format": mode}}
        chat = build_chat_model(ResolvedModel(
            profile_id=f"custom:gpt5pro-{mode}",
            display_name="GPT-5 Pro",
            source="system",
            adapter_type="openai_compatible",
            provider="openai",
            model_name="gpt-5-pro",
            base_url="https://example.invalid/v1",
            api_key="sk-placeholder",
            input_modalities=frozenset({"text", "image"}),
            extra_config=extra,
        ))
        assert chat.use_responses_api is False
        payload = chat._get_request_payload([img_msg, ai_msg])
        assert "messages" in payload and "input" not in payload
        assert payload["messages"][0]["content"][1]["type"] == "image_url"


@pytest.mark.parametrize("mode", ["openai", "reasoning_content", "reasoning_details", "think_tags"])
def test_openai_refusal_json_and_sse_trigger_model_refusal_middleware(mode):
    import json

    import httpx
    from deepagents import create_deep_agent
    from langchain_core.exceptions import ModelRefusalError
    from langchain_core.messages import HumanMessage

    from melonclaw.core.agent_errors import execution_error_code

    def make_model(handler):
        async_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        return ProviderChatOpenAI(
            model="gpt-4o",
            api_key="sk-placeholder",
            base_url="https://offline.invalid/v1",
            use_responses_api=False,
            max_retries=0,
            reasoning_format=mode,
            http_async_client=async_client,
        ), async_client

    # 1. 非流式 JSON 含 message.refusal
    def json_refusal(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "created": 1700000000,
            "model": "gpt-4o",
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": None, "refusal": "I cannot assist with that."},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
        })

    # 2. 流式 SSE 先输出正文再分片输出 delta.refusal
    def sse_text_then_refusal(_request: httpx.Request) -> httpx.Response:
        chunks = [
            {"id": "c1", "object": "chat.completion.chunk", "created": 1700000000, "model": "gpt-4o",
             "choices": [{"index": 0, "delta": {"role": "assistant", "content": "部分正文"}, "finish_reason": None}]},
            {"id": "c1", "object": "chat.completion.chunk", "created": 1700000000, "model": "gpt-4o",
             "choices": [{"index": 0, "delta": {"refusal": "无法"}, "finish_reason": None}]},
            {"id": "c1", "object": "chat.completion.chunk", "created": 1700000000, "model": "gpt-4o",
             "choices": [{"index": 0, "delta": {"refusal": "继续"}, "finish_reason": None}]},
            {"id": "c1", "object": "chat.completion.chunk", "created": 1700000000, "model": "gpt-4o",
             "choices": [{"index": 0, "delta": {}, "finish_reason": "refusal"}]},
        ]
        body = "".join(f"data: {json.dumps(item)}\n\n" for item in chunks) + "data: [DONE]\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode("utf-8"))

    # 3. 流式 SSE 仅带 finish_reason="refusal" 且无 delta.refusal 文案
    def sse_finish_reason_only(_request: httpx.Request) -> httpx.Response:
        chunks = [
            {"id": "c2", "object": "chat.completion.chunk", "created": 1700000000, "model": "gpt-4o",
             "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]},
            {"id": "c2", "object": "chat.completion.chunk", "created": 1700000000, "model": "gpt-4o",
             "choices": [{"index": 0, "delta": {}, "finish_reason": "refusal"}]},
        ]
        body = "".join(f"data: {json.dumps(item)}\n\n" for item in chunks) + "data: [DONE]\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode("utf-8"))

    async def run():
        # 非流式（ainvoke）
        model, client = make_model(json_refusal)
        try:
            agent = create_deep_agent(model=model)
            with pytest.raises(ModelRefusalError) as caught:
                await agent.ainvoke({"messages": [HumanMessage(content="test")]})
            assert execution_error_code(caught.value) == "model_refusal"
        finally:
            await client.aclose()

        # 流式（astream -> 实际聊天执行路径）覆盖先输出正文再分片拒答、仅 finish_reason 两种场景
        for handler, expected_text in ((sse_text_then_refusal, "无法继续"), (sse_finish_reason_only, "")):
            model, client = make_model(handler)
            try:
                agent = create_deep_agent(model=model)
                with pytest.raises(ModelRefusalError) as caught:
                    async for _ in agent.astream({"messages": [HumanMessage(content="test")]}, stream_mode="messages"):
                        pass
                assert execution_error_code(caught.value) == "model_refusal"
                if expected_text:
                    assert expected_text in str(caught.value)
            finally:
                await client.aclose()

    asyncio.run(run())
