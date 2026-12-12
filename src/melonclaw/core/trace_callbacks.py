"""保留官方回调层级和用量解析，仅在错误进入 SDK 前移除敏感文本。"""

from langchain_core.messages import ToolMessage
from langfuse.langchain import CallbackHandler
from langgraph.errors import GraphInterrupt

from melonclaw.core.trace_privacy import (
    GENUI_CONTENT_OMITTED,
    genui_trace_error_code,
    is_genui_tool,
    redact_text,
)


def _safe_error(error, capture_content):
    # Interrupt is a framework control signal; its identity is used by the SDK.
    if isinstance(error, GraphInterrupt):
        return error
    return RuntimeError(redact_text(str(error)) if capture_content else type(error).__name__)


class TraceCallbackHandler(CallbackHandler):
    def __init__(self, *, public_key, capture_content=True):
        super().__init__(public_key=public_key)
        self.capture_content = capture_content
        self._genui_runs = set()

    def on_chain_start(self, serialized, inputs, **kwargs):
        # Keep the runtime/tool name unchanged; give the known subagent a clear
        # telemetry name so the official handler types it as an agent.
        name = kwargs.get("name", "")
        if name == "general-purpose":
            kwargs["name"] = "general-purpose-agent"
        elif name.endswith((".before_agent", ".after_agent")):
            # Lifecycle middleware is a chain, not an independent agent.
            kwargs["name"] = name.removesuffix("_agent")
        return super().on_chain_start(serialized, inputs, **kwargs)

    def on_chain_error(self, error, **kwargs):
        return super().on_chain_error(_safe_error(error, self.capture_content), **kwargs)

    def on_llm_error(self, error, **kwargs):
        return super().on_llm_error(_safe_error(error, self.capture_content), **kwargs)

    def on_tool_start(self, serialized, input_str, *, run_id, **kwargs):
        if is_genui_tool(kwargs.get("name")) or is_genui_tool((serialized or {}).get("name")):
            self._genui_runs.add(run_id)
            input_str = GENUI_CONTENT_OMITTED
            kwargs.pop("inputs", None)
        return super().on_tool_start(serialized, input_str, run_id=run_id, **kwargs)

    def on_tool_end(self, output, *, run_id, **kwargs):
        if run_id in self._genui_runs:
            self._genui_runs.discard(run_id)
            kwargs.pop("inputs", None)
            if isinstance(output, ToolMessage) and output.status == "error":
                output = ToolMessage(content=genui_trace_error_code(output.content),
                                     tool_call_id=output.tool_call_id, status="error")
            else:
                output = GENUI_CONTENT_OMITTED
        return super().on_tool_end(output, run_id=run_id, **kwargs)

    def on_tool_error(self, error, *, run_id, **kwargs):
        if run_id in self._genui_runs:
            self._genui_runs.discard(run_id)
            error = RuntimeError("GENUI_TOOL_ERROR")
            kwargs.pop("inputs", None)
        return super().on_tool_error(_safe_error(error, self.capture_content), run_id=run_id, **kwargs)

    def _convert_message_to_dict(self, message):
        # The SDK's conversion itself drops ToolMessage.name, so mask before it.
        if isinstance(message, ToolMessage) and is_genui_tool(message.name):
            return {"role": "tool", "content": GENUI_CONTENT_OMITTED}
        return super()._convert_message_to_dict(message)

    def on_retriever_error(self, error, **kwargs):
        return super().on_retriever_error(_safe_error(error, self.capture_content), **kwargs)
