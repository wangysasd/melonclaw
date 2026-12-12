"""模型与工具重试及执行失败分类；不暴露供应商响应或凭据。"""

import anthropic
import httpx
import openai
from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain.agents.middleware.tool_call_limit import ToolCallLimitExceededError
from langchain_core.exceptions import (
    ContextOverflowError,
    ModelInvalidRequestError,
    ModelRefusalError,
)
from langchain_core.tools import ToolException

from melonclaw.core.chat_model import (
    ModelInvocationError,
    is_anthropic_message_format_error,
)

TRANSIENT_HTTP_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})


class TransientToolError(RuntimeError):
    """可安全重试的脱敏工具瞬时异常（如超时、网络抖动、429/5xx）。"""


def retry_transient_model_error(exc: Exception) -> bool:
    """仅重试瞬时网络/限流/网关错误，输出过任何片段就停止重试。"""
    if isinstance(exc, ModelInvocationError):
        if exc.partial_output:
            return False
        exc = exc.__cause__ or exc
    if isinstance(exc, (
        openai.APIConnectionError,
        openai.APITimeoutError,
        anthropic.APIConnectionError,
        anthropic.APITimeoutError,
        httpx.TimeoutException,
        httpx.NetworkError,
    )):
        return True
    return (
        isinstance(exc, (openai.APIStatusError, anthropic.APIStatusError))
        and exc.status_code in {429, 500, 502, 503, 504}
    )


def retry_transient_tool_error(exc: Exception) -> bool:
    """仅对白名单只读工具的瞬时网络/超时/限流/5xx 错误启用自动重试。"""
    if isinstance(exc, (TransientToolError, httpx.TimeoutException, httpx.NetworkError, TimeoutError, ConnectionError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        status_code = getattr(exc.response, "status_code", None)
        return status_code in TRANSIENT_HTTP_STATUS_CODES
    return False


def execution_error_code(exc: Exception) -> str:
    if isinstance(exc, ModelRefusalError) or isinstance(exc.__cause__, ModelRefusalError):
        return "model_refusal"
    if is_anthropic_message_format_error(exc):
        return "anthropic_message_format_error"
    if isinstance(exc, (ModelCallLimitExceededError, ToolCallLimitExceededError)):
        return "agent_call_limit_exceeded"
    if isinstance(exc, (ModelInvocationError, ContextOverflowError, ModelInvalidRequestError)):
        return "model_execution_failed"
    return "tool_execution_failed" if isinstance(exc, ToolException) else "agent_execution_failed"


def execution_error_message(error_code: str) -> str | None:
    if error_code == "assistant_snapshot_save_failed":
        return "回复保存失败，正在核对会话历史。"
    if error_code == "model_refusal":
        return "模型拒绝了本次请求，请调整输入内容后重试。"
    if error_code == "anthropic_message_format_error":
        return "Anthropic 协议消息格式不兼容，请联系管理员排查或新建会话重试。"
    return None
