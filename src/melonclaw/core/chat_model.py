"""创建可注入 Deep Agents 的 LangChain ChatModel。"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from typing import Any

from langchain_anthropic import ChatAnthropic
from langchain_core.exceptions import (
    ContextOverflowError,
    ModelInvalidRequestError,
    ModelRefusalError,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_openai import ChatOpenAI
from pydantic import Field

from melonclaw.core.model_catalog import ResolvedModel, validate_provider_protocol
from melonclaw.core.reasoning import ThinkTagParser, protocol_options, reasoning_blocks

_INVALID_REQUEST_SAFE_MESSAGE = (
    "模型请求不被当前模型接受，请检查输入内容、附件格式或模型配置。"
)


def _meta_is_refusal(metadata: Any) -> bool:
    if not isinstance(metadata, Mapping):
        return False
    return (
        metadata.get("finish_reason") == "refusal"
        or metadata.get("normalized_finish_reason") == "refusal"
    )


def _choice_is_refusal(choice: Mapping[str, Any], message: Any) -> bool:
    return choice.get("finish_reason") == "refusal" or _meta_is_refusal(
        getattr(message, "response_metadata", None)
    )


class ModelInvocationError(RuntimeError):
    """模型调用失败；保留 cause 和流式输出标记供重试分类。"""

    def __init__(self, message: str, *, partial_output: bool = False) -> None:
        super().__init__(message)
        self.partial_output = partial_output


class ProviderChatOpenAI(ChatOpenAI):
    """供应商请求头按凭据处理，禁止进入模型 repr 和 LangChain 序列化。"""

    default_headers: Mapping[str, str] | None = Field(default=None, repr=False)
    reasoning_format: str = "openai"
    use_responses_api: bool | None = False

    def _convert_chunk_to_generation_chunk(self, chunk, default_chunk_class, base_generation_info):
        generation = super()._convert_chunk_to_generation_chunk(chunk, default_chunk_class, base_generation_info)
        if generation is None:
            return None
        choices = chunk.get("choices", [])
        choice = choices[0] if choices and isinstance(choices[0], Mapping) else {}
        raw = choice.get("delta") or {} if isinstance(choice, Mapping) else {}
        refusal = raw.get("refusal") if isinstance(raw.get("refusal"), str) and raw.get("refusal") else None
        if self.reasoning_format in {"reasoning_content", "reasoning_details"}:
            blocks = reasoning_blocks(raw, self.reasoning_format)
            if refusal:
                blocks.append({"type": "refusal", "refusal": refusal})
            generation.message.content = blocks
            field = self.reasoning_format
            if field in raw:
                if field == "reasoning_details":
                    # LangChain 按 index 合并字典会拼接 format / signature 等字段。
                    # 无 index 的包只按顺序追加，回传时展开原始供应商片段。
                    generation.message.additional_kwargs["melonclaw_reasoning_details"] = [{"items": raw[field]}]
                else:
                    generation.message.additional_kwargs[field] = raw[field]
        elif self.reasoning_format == "think_tags":
            if refusal:
                generation.message.additional_kwargs["melonclaw_refusal"] = refusal
        elif refusal:
            generation.message.additional_kwargs["refusal"] = refusal
        return generation

    def _create_chat_result(self, response, generation_info=None):
        result = super()._create_chat_result(response, generation_info)
        raw = response if isinstance(response, dict) else response.model_dump()
        choices = raw.get("choices") or []
        if self.reasoning_format == "openai":
            for generation, choice in zip(result.generations, choices, strict=False):
                message = generation.message
                if _choice_is_refusal(choice, message) and not any(
                    block.get("type") == "refusal" for block in message.content_blocks
                ):
                    if isinstance(message.content, list):
                        message.content = [*message.content, {"type": "refusal", "refusal": ""}]
                    elif isinstance(message.content, str) and message.content:
                        message.content = [
                            {"type": "text", "text": message.content},
                            {"type": "refusal", "refusal": ""},
                        ]
                    else:
                        message.content = [{"type": "refusal", "refusal": ""}]
            return result
        for generation, choice in zip(result.generations, choices, strict=True):
            message = generation.message
            row = choice["message"]
            if self.reasoning_format == "think_tags":
                message.additional_kwargs["melonclaw_raw_content"] = row.get("content") or ""
                blocks = ThinkTagParser().feed(row.get("content") or "", final=True)
            else:
                blocks = reasoning_blocks(row, self.reasoning_format)
                if self.reasoning_format in row:
                    message.additional_kwargs[self.reasoning_format] = row[self.reasoning_format]
            refusal = row.get("refusal")
            if isinstance(refusal, str) and refusal:
                blocks.append({"type": "refusal", "refusal": refusal})
            elif _choice_is_refusal(choice, message):
                blocks.append({"type": "refusal", "refusal": ""})
            message.content = blocks
            message.response_metadata["output_version"] = "v1"
        return result

    def _get_request_payload(self, input_, *, stop=None, **kwargs):
        messages = self._convert_input(input_).to_messages()
        if self.reasoning_format == "openai":
            return super()._get_request_payload(input_, stop=stop, **kwargs)
        outbound = []
        for message in messages:
            if isinstance(message, AIMessage):
                if self.reasoning_format == "think_tags":
                    content = message.additional_kwargs.get("melonclaw_raw_content", message.content)
                else:
                    content = message.content if isinstance(message.content, str) else "".join(
                        block["text"] for block in message.content if block.get("type") == "text"
                    )
                message = message.model_copy(update={"content": content})
            outbound.append(message)
        payload = super()._get_request_payload(outbound, stop=stop, **kwargs)
        for original, wire in zip(messages, payload.get("messages", []), strict=True):
            if isinstance(original, AIMessage) and self.reasoning_format in {"reasoning_content", "reasoning_details"}:
                value = original.additional_kwargs.get(self.reasoning_format)
                if self.reasoning_format == "reasoning_details" and "melonclaw_reasoning_details" in original.additional_kwargs:
                    value = [item for packet in original.additional_kwargs["melonclaw_reasoning_details"] for item in packet["items"]]
                if value is not None:
                    wire[self.reasoning_format] = value
        return payload

    async def _agenerate(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return await super()._agenerate(*args, **kwargs)
        except (ContextOverflowError, ModelRefusalError):
            raise
        except ModelInvalidRequestError:
            # 不把原始供应商错误正文挂进异常链，防止被外部追踪或日志打印泄露。
            raise ModelInvalidRequestError(_INVALID_REQUEST_SAFE_MESSAGE) from None
        except Exception as exc:
            raise ModelInvocationError("模型请求失败，请检查模型服务状态或配置。") from exc

    async def _astream(self, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        parser = ThinkTagParser()
        ordinal = -1
        last_kind = None
        last = None
        partial_output = False
        saw_refusal = False
        saw_refusal_finish = False
        try:
            async for chunk in super()._astream(*args, **kwargs):
                if isinstance(chunk.message, AIMessageChunk):
                    last = chunk
                    if self.reasoning_format != "openai":
                        if self.reasoning_format == "think_tags":
                            raw = chunk.message.content
                            chunk.message.additional_kwargs["melonclaw_raw_content"] = raw
                            blocks = parser.feed(raw) if isinstance(raw, str) else list(raw)
                            refusal_text = chunk.message.additional_kwargs.pop("melonclaw_refusal", None)
                            if isinstance(refusal_text, str) and refusal_text:
                                blocks.append({"type": "refusal", "refusal": refusal_text})
                        else:
                            blocks = list(chunk.message.content) if isinstance(chunk.message.content, list) else []
                        for block in blocks:
                            if block.get("type") == "refusal":
                                saw_refusal = True
                            if block["type"] != last_kind:
                                ordinal += 1
                                last_kind = block["type"]
                            block["index"] = ordinal
                        blocks.extend({**call, "index": 10000 + call["index"], "type": "tool_call_chunk"}
                                      for call in chunk.message.tool_call_chunks)
                        chunk.message.content = blocks
                        chunk.message.response_metadata["output_version"] = "v1"
                    elif chunk.message.additional_kwargs.get("refusal"):
                        saw_refusal = True
                    if _meta_is_refusal(chunk.generation_info) or _meta_is_refusal(
                        chunk.message.response_metadata
                    ):
                        saw_refusal_finish = True
                partial_output |= bool(
                    chunk.message.content
                    or chunk.message.tool_call_chunks
                    or chunk.message.additional_kwargs.get("refusal")
                )
                yield chunk
            if self.reasoning_format == "think_tags" and last is not None:
                tail = parser.feed("", final=True)
                if tail:
                    for block in tail:
                        if block["type"] != last_kind:
                            ordinal += 1
                            last_kind = block["type"]
                        block["index"] = ordinal
                    yield last.model_copy(
                        update={
                            "message": AIMessageChunk(content=tail, response_metadata={"output_version": "v1"}),
                            "generation_info": None,
                        }
                    )
            if saw_refusal_finish and not saw_refusal and last is not None:
                if self.reasoning_format != "openai":
                    ordinal += 1
                    refusal_msg = AIMessageChunk(
                        content=[{"type": "refusal", "refusal": "", "index": ordinal}],
                        response_metadata={"output_version": "v1"},
                    )
                else:
                    refusal_msg = AIMessageChunk(
                        content=[{"type": "refusal", "refusal": ""}],
                        response_metadata={"model_provider": "openai"},
                    )
                yield last.model_copy(update={"message": refusal_msg, "generation_info": None})
        except (ContextOverflowError, ModelRefusalError) as exc:
            if isinstance(exc, ContextOverflowError) and partial_output:
                raise ModelInvocationError("模型输出中断，上下文超出限制。", partial_output=True) from exc
            raise
        except ModelInvalidRequestError:
            if partial_output:
                raise ModelInvocationError(
                    "模型请求失败，请检查模型服务状态或配置。", partial_output=True,
                ) from None
            raise ModelInvalidRequestError(_INVALID_REQUEST_SAFE_MESSAGE) from None
        except Exception as exc:
            raise ModelInvocationError("模型请求失败，请检查模型服务状态或配置。", partial_output=partial_output) from exc

    @property
    def lc_secrets(self) -> dict[str, str]:
        return {**super().lc_secrets, "default_headers": "MELONCLAW_PROVIDER_HEADERS"}


ANTHROPIC_MESSAGE_FORMAT_MARKERS = (
    "Received multiple non-consecutive system messages",
    "Anthropic message content must be",
    "Dict content block must have a type key",
    "Content blocks must be str or dict",
)


def is_anthropic_message_format_error(exc: BaseException | None) -> bool:
    """识别 langchain-anthropic 组装 Messages 请求时的协议格式校验失败。"""

    current: BaseException | None = exc
    for _ in range(4):
        if current is None:
            return False
        if isinstance(current, ValueError):
            text = str(current)
            if any(marker in text for marker in ANTHROPIC_MESSAGE_FORMAT_MARKERS):
                return True
        current = current.__cause__
    return False


class ProviderChatAnthropic(ChatAnthropic):
    """供应商请求头按凭据处理，禁止进入模型 repr 和 LangChain 序列化。"""

    default_headers: Mapping[str, str] | None = Field(default=None, repr=False)

    async def _agenerate(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return await super()._agenerate(*args, **kwargs)
        except (ContextOverflowError, ModelRefusalError):
            raise
        except ModelInvalidRequestError:
            raise ModelInvalidRequestError(_INVALID_REQUEST_SAFE_MESSAGE) from None
        except Exception as exc:
            if is_anthropic_message_format_error(exc):
                raise
            raise ModelInvocationError("模型请求失败，请检查模型服务状态或配置。") from exc

    async def _astream(self, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        partial_output = False
        try:
            async for chunk in super()._astream(*args, **kwargs):
                partial_output |= bool(chunk.message.content or chunk.message.tool_call_chunks)
                yield chunk
        except (ContextOverflowError, ModelRefusalError) as exc:
            if isinstance(exc, ContextOverflowError) and partial_output:
                raise ModelInvocationError("模型输出中断，上下文超出限制。", partial_output=True) from exc
            raise
        except ModelInvalidRequestError:
            if partial_output:
                raise ModelInvocationError(
                    "模型请求失败，请检查模型服务状态或配置。", partial_output=True,
                ) from None
            raise ModelInvalidRequestError(_INVALID_REQUEST_SAFE_MESSAGE) from None
        except Exception as exc:
            if is_anthropic_message_format_error(exc):
                raise
            raise ModelInvocationError(
                "模型请求失败，请检查模型服务状态或配置。", partial_output=partial_output,
            ) from exc

    @property
    def lc_secrets(self) -> dict[str, str]:
        return {**super().lc_secrets, "default_headers": "MELONCLAW_PROVIDER_HEADERS"}


def _with_profile(chat_model: BaseChatModel, model: ResolvedModel, output_reserve: int) -> BaseChatModel:
    supports_image = "image" in model.input_modalities
    supports_pdf = "file" in model.input_modalities
    # OpenAI Chat Completions 协议（显式固定 use_responses_api=False）不支持 role="tool"
    # 携带图片/文件块，Anthropic Messages API 原生支持 tool_result 携带 image/document；
    # 显式声明可让 UnsupportedContentMiddleware 准确拦截，避免缺失字段按“支持”放行。
    supports_tool_media = model.adapter_type == "anthropic"
    profile = {
        "max_input_tokens": model.context_window - output_reserve,
        "max_output_tokens": output_reserve,
        "image_inputs": supports_image,
        "pdf_inputs": supports_pdf,
        "audio_inputs": "audio" in model.input_modalities,
        "video_inputs": "video" in model.input_modalities,
        "image_tool_message": supports_image and supports_tool_media,
        "pdf_tool_message": supports_pdf and supports_tool_media,
    }
    return chat_model.model_copy(update={"profile": profile})


def build_chat_model(model: ResolvedModel, *, output_reserve: int = 4096) -> BaseChatModel:
    """按一次运行解析出的模型配置创建 ChatModel，不打印凭据。"""

    # adapter_type 是唯一的工厂分派键。Base URL 和 Key 已在 ResolvedModel 中解析完成。
    if model.adapter_type == "anthropic":
        validate_provider_protocol(model.adapter_type, model.request_headers, model.extra_config)
        # Yuxi 构造 ChatAnthropic 时只传 model、api_key、base_url。
        # 调用方的 max_completion_tokens 会改名为 max_tokens；这里的输出预留就是这一项。
        chat_model = ProviderChatAnthropic(
            model=model.model_name,
            api_key=model.api_key,
            base_url=model.base_url,
            max_tokens=output_reserve,
            max_retries=0,
            default_headers=model.request_headers,
        )
        return _with_profile(chat_model, model, output_reserve)
    if model.adapter_type != "openai_compatible":
        raise ValueError(
            f"没有为 adapter_type={model.adapter_type!r} 配置模型工厂。"
        )

    reasoning_format, extra_body = protocol_options(model.extra_config)
    chat_model = ProviderChatOpenAI(
        model=model.model_name,
        api_key=model.api_key,
        base_url=model.base_url,
        use_responses_api=False,
        temperature=0,
        max_retries=0,
        max_tokens=output_reserve,
        stream_usage=True,
        default_headers=model.request_headers,
        extra_body=extra_body,
        reasoning_format=reasoning_format,
    )
    return _with_profile(chat_model, model, output_reserve)
