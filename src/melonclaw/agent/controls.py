"""主 Agent 与子 Agent 共用的官方运行控制组装。"""

import re

import httpx
from deepagents.middleware import SummarizationToolMiddleware
from langchain.agents.middleware import (
    ClearToolUsesEdit,
    ContextEditingMiddleware,
    ModelCallLimitMiddleware,
    ModelRetryMiddleware,
    TodoListMiddleware,
    ToolCallLimitMiddleware,
    ToolErrorMiddleware,
    ToolRetryMiddleware,
)
from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain.agents.middleware.tool_call_limit import ToolCallLimitExceededError
from langchain_core.exceptions import (
    ContextOverflowError,
    ModelInvalidRequestError,
    ModelRefusalError,
)
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import ToolException
from langgraph.constants import TAG_NOSTREAM

from melonclaw.agent.profile import CHAT_MAIN, AgentProfile
from melonclaw.core.agent_errors import (
    TransientToolError,
    retry_transient_model_error,
    retry_transient_tool_error,
)
from melonclaw.core.chat_model import ModelInvocationError
from melonclaw.core.config import Settings
from melonclaw.core.model_catalog import DEFAULT_CONTEXT_WINDOW
from melonclaw.core.task_policy import TaskExecutionError
from melonclaw.core.tool_redaction import build_tool_result_pii_middleware, known_runtime_secrets
from melonclaw.middleware.genui_budget import GenUIAttemptBudgetMiddleware
from melonclaw.middleware.invalid_tool_call_recovery import InvalidToolCallRecoveryMiddleware
from melonclaw.middleware.summarization import ToolPoolSummarizationMiddleware
from melonclaw.middleware.task_budget import TaskBudgetMiddleware
from melonclaw.middleware.todo import DisabledTodoMiddleware
from melonclaw.middleware.tool_selection import ToolPoolMiddleware
from melonclaw.middleware.usage_observation import UsageObservationMiddleware
from melonclaw.output.formatting import sanitize_text

TODO_GUIDANCE = "复杂任务（三个及以上步骤）可使用 write_todos 规划并更新进度。简单问答直接回答，不建立清单。新任务不要沿用旧任务的清单。"
TODO_TOOL_DESCRIPTION = (
    "创建或更新当前复杂任务（3 步及以上）的结构化进度清单；简单问答或 1～2 步任务不要调用。"
    "每项状态仅用 pending、in_progress、completed：开始前先标 in_progress，"
    "彻底完成后立即标 completed（遇错或未完成保持 in_progress），勿批量延迟更新或并行调用；"
    "计划变化时同步增删。此工具仅跟踪进度，最终结果仍须在正文回复。"
)
COMPACT_TOOL_GUIDANCE = "完成较长的阶段性调研或大批工具调用并整理出阶段结论后，如上下文已明显变长，可主动调用 compact_conversation 压缩早期对话历史；简短对话无需调用。"
CONTEXT_EDITING_EXCLUDED_TOOLS = ("find_tools", "write_todos", "ask_user", "compact_conversation")
RETRYABLE_READ_ONLY_TOOLS = ("internet_search", "web_fetch")

_HOST_PATH_PATTERN = re.compile(r"(?:^|[\s'\"(])(?:/(?:Users|home|var|etc|tmp|opt|srv|private)/|[A-Za-z]:\\)")


def _safe_tool_message(text: str, *, fallback: str) -> str:
    cleaned = sanitize_text(text).strip()
    if not cleaned or _HOST_PATH_PATTERN.search(cleaned):
        return fallback
    return cleaned


def _format_recoverable_tool_error(exc: Exception, request) -> str | None:
    """将可恢复的工具执行异常收敛为脱敏错误消息；系统硬边界异常原样放行。"""
    if isinstance(
        exc,
        (
            ModelCallLimitExceededError,
            ToolCallLimitExceededError,
            TaskExecutionError,
            ContextOverflowError,
            ModelInvalidRequestError,
            ModelRefusalError,
            ModelInvocationError,
        ),
    ):
        return None

    tool_name = request.tool.name if request.tool else request.tool_call["name"]
    if isinstance(exc, TransientToolError):
        return _safe_tool_message(str(exc), fallback=f"工具 {tool_name} 暂时不可用，请稍后重试。")
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return f"工具 {tool_name} 调用超时，请稍后重试。"
    if isinstance(exc, (httpx.NetworkError, ConnectionError)):
        return f"工具 {tool_name} 网络连接失败，请稍后重试。"
    if isinstance(exc, httpx.HTTPStatusError):
        status_code = getattr(exc.response, "status_code", None)
        if status_code is not None:
            return f"工具 {tool_name} 远端服务返回 HTTP {status_code} 错误。"
        return f"工具 {tool_name} 远端服务返回错误，请稍后重试。"
    if isinstance(exc, ExceptionGroup):
        parts = []
        for child in exc.exceptions:
            if not isinstance(child, Exception):
                return None
            formatted = _format_recoverable_tool_error(child, request)
            if formatted is None:
                return None
            if formatted not in parts:
                parts.append(formatted)
        return "；".join(parts) if parts else None
    if isinstance(exc, ToolException):
        return _safe_tool_message(str(exc), fallback=f"工具 {tool_name} 执行失败，请检查参数或稍后重试。")
    if tool_name in RETRYABLE_READ_ONLY_TOOLS and isinstance(exc, (RuntimeError, ValueError)):
        return _safe_tool_message(str(exc), fallback=f"工具 {tool_name} 执行失败，请稍后重试。")
    return None


def _per_tool_soft_limit_middlewares(
    settings: Settings, *, profile: AgentProfile
) -> list[ToolCallLimitMiddleware]:
    """为高频/易循环工具构造单工具软限额，超限温和拒绝而不中断整轮执行。"""
    configured: list[tuple[str, int]] = [
        ("internet_search", settings.agent_search_tool_call_limit),
    ]
    if profile.chat:
        configured.append(("web_fetch", settings.agent_fetch_tool_call_limit))
    if profile.interactive and settings.agent_interpreter_enabled:
        configured.append(("eval", settings.agent_eval_tool_call_limit))
    if profile.scope == "main":
        configured.append(("task", settings.agent_task_tool_call_limit))
    return [
        ToolCallLimitMiddleware(
            tool_name=tool_name,
            thread_limit=limit,
            exit_behavior="continue",
        )
        for tool_name, limit in configured
        if limit > 0
    ]


def build_agent_controls(
    model, backend, settings: Settings, *,
    context_window: int = DEFAULT_CONTEXT_WINDOW, profile: AgentProfile = CHAT_MAIN,
    tool_pool: ToolPoolMiddleware | None = None,
    allow_compact_tool: bool = False,
    extensions=(),
):
    trigger_tokens = settings.summary_trigger_tokens(context_window)
    scope = profile.scope
    controls = []
    if profile.chat:
        context_editing = None
        if settings.agent_context_editing_enabled:
            context_editing = ContextEditingMiddleware(
                edits=[
                    ClearToolUsesEdit(
                        trigger=settings.context_editing_trigger_tokens(context_window),
                        keep=settings.agent_context_editing_keep,
                        exclude_tools=CONTEXT_EDITING_EXCLUDED_TOOLS,
                    )
                ]
            )
        # 摘要模型继承执行 callback，但摘要正文不能混入聊天流。
        summary_model = model.with_config(RunnableConfig(tags=[TAG_NOSTREAM]))
        summarization = ToolPoolSummarizationMiddleware(
            model=summary_model, backend=backend, tool_pool=tool_pool,
            context_editing=context_editing,
            trigger=("tokens", trigger_tokens),
            keep=("tokens", settings.agent_summary_keep_tokens),
            trim_tokens_to_summarize=trigger_tokens,
        )
        controls.extend([
            summarization,
            TaskBudgetMiddleware(reset_todos=settings.agent_todo_enabled),
            # after_model 逆序，先计数再回跳。
            InvalidToolCallRecoveryMiddleware(),
            ModelCallLimitMiddleware(thread_limit=settings.agent_model_call_limit, exit_behavior="error"),
            ToolCallLimitMiddleware(thread_limit=settings.agent_tool_call_limit, exit_behavior="error"),
        ])
    # 后台每次新建 thread，非法响应由 TaskPolicy 整批拒绝，总预算由 TaskRunControl 管理。
    controls.extend([
        *_per_tool_soft_limit_middlewares(settings, profile=profile),
        *(
            [build_tool_result_pii_middleware(settings)]
            if settings.agent_tool_result_pii_redaction_enabled
            else []
        ),
        *(
            [
                GenUIAttemptBudgetMiddleware(
                    known_secrets=known_runtime_secrets(settings),
                    scrub_model_response=not settings.agent_tool_result_pii_redaction_enabled,
                )
            ]
            if profile.interactive
            else []
        ),
        # ToolErrorMiddleware 必须位于 ToolRetryMiddleware 外层，接住重试耗尽及可恢复工具异常。
        ToolErrorMiddleware(on_error=_format_recoverable_tool_error),
        ToolRetryMiddleware(
            max_retries=settings.agent_tool_retry_max_retries,
            tools=list(RETRYABLE_READ_ONLY_TOOLS),
            retry_on=retry_transient_tool_error,
            on_failure="error",
            initial_delay=settings.agent_tool_retry_initial_delay,
            max_delay=settings.agent_tool_retry_max_delay,
        ),
        ModelRetryMiddleware(max_retries=settings.agent_retry_max_retries,
                             initial_delay=settings.agent_retry_initial_delay,
                             max_delay=settings.agent_retry_max_delay,
                             retry_on=retry_transient_model_error, on_failure="error"),
    ])
    if profile.interactive and allow_compact_tool and settings.agent_compact_tool_enabled:
        controls.append(
            SummarizationToolMiddleware(summarization, system_prompt=COMPACT_TOOL_GUIDANCE)
        )
    if settings.agent_todo_enabled:
        controls.append(
            TodoListMiddleware(
                system_prompt=TODO_GUIDANCE,
                tool_description=TODO_TOOL_DESCRIPTION,
            )
        )
    else:
        controls.append(DisabledTodoMiddleware())
    controls.extend(extensions)
    if settings.agent_usage_enabled:
        controls.append(UsageObservationMiddleware(context_window=context_window,
                                                   trigger_tokens=trigger_tokens,
                                                   scope=scope))
    return controls
