"""不依赖聊天消息表的无人值守执行核心，供 Web 内置执行器调用。"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain.agents.middleware.tool_call_limit import ToolCallLimitExceededError
from langchain_core.exceptions import ContextOverflowError, ModelRefusalError
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.errors import GraphDrained

from melonclaw.core.agent_context import AgentContext
from melonclaw.core.agent_errors import execution_error_message
from melonclaw.core.chat_model import ModelInvocationError
from melonclaw.core.config import Settings
from melonclaw.core.run_control import accepts_control_kwarg, track_run_control
from melonclaw.core.task_policy import TaskExecutionError, TaskRunControl
from melonclaw.core.task_snapshot import task_thread_id
from melonclaw.core.tracing import trace_config
from melonclaw.output.content import answer_text
from melonclaw.output.formatting import sanitize_text

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TaskOutcome:
    status: str
    result_markdown: str
    result_is_partial: bool
    error_code: str | None = None
    error_message: str | None = None


@dataclass
class TaskProgress:
    """白名单公开投影；不接受 reasoning、工具参数/原始结果或任意事件字段。"""

    result_limit: int
    text: str = ""
    complete_answer: bool = False
    _completion_candidate: str = ""

    def __post_init__(self):
        if self.result_limit < 1:
            raise ValueError("任务结果限制必须为正数。")

    def consume(self, namespace, update: dict) -> None:
        if update.get("__interrupt__"):
            raise TaskExecutionError("interaction_required", "任务需要人工交互，无法无人值守完成。")
        for state in update.values():
            if not isinstance(state, dict):
                continue
            messages = state.get("messages", [])
            if not isinstance(messages, (list, tuple)):
                messages = [messages]
            for message in messages:
                if isinstance(message, AIMessage) and not namespace:
                    text = sanitize_text(answer_text(message.content))
                    if message.tool_calls or message.invalid_tool_calls:
                        self.complete_answer = False
                        if text:
                            self.text = text[: self.result_limit]
                            if len(text) > self.result_limit:
                                raise TaskExecutionError(
                                    "result_limit", "文字结果超过上限，已保留不完整内容。"
                                )
                            if any(
                                call.get("name") == "complete_task" for call in message.tool_calls
                            ):
                                self._completion_candidate = text
                        continue
                    if text.strip():
                        self._completion_candidate = ""
                        self.complete_answer = True
                        self.text = text[: self.result_limit]
                        if len(text) > self.result_limit:
                            raise TaskExecutionError(
                                "result_limit", "文字结果超过上限，已保留不完整内容。"
                            )
                    elif self._completion_candidate:
                        self.text = self._completion_candidate
                        self._completion_candidate = ""
                        self.complete_answer = True
                    else:
                        self.complete_answer = False


async def execute_task_agent(
    agent: Any,
    *,
    run_id: UUID,
    instruction: str,
    context: AgentContext,
    control: TaskRunControl,
    settings: Settings,
    progress: TaskProgress | None = None,
    timeout_seconds: float | None = None,
) -> TaskOutcome:
    """终态只表示本地执行结果；执行器必须在持有单实例会话锁的连接上提交才算完成。

    此函数不写 TaskRun、聊天、通知或日志，不自动恢复任何 interrupt。
    执行器在取消/会话丢失时应同时 control.stop() 和 cancel 当前协程。
    """
    if context.memory_enabled or context.memory_admin or context.conversation_id:
        raise ValueError("任务上下文不能绑定聊天或启用长期记忆。")
    if not instruction.strip() or len(instruction.strip()) > 12_000:
        raise ValueError("任务要求或执行时限无效。")
    progress = (
        progress
        if progress is not None
        else TaskProgress(
            settings.task_result_max_chars,
        )
    )
    effective_timeout = (
        timeout_seconds
        if timeout_seconds is not None
        else float(settings.task_execution_timeout_seconds)
    )
    config = trace_config({"configurable": {"thread_id": task_thread_id(run_id)}})
    status, code, error = "succeeded", None, None
    try:
        control.check()
        stream_kwargs: dict[str, Any] = {
            "context": context,
            "stream_mode": "updates",
            "subgraphs": True,
        }
        if accepts_control_kwarg(agent.astream):
            stream_kwargs["control"] = control.graph_control
        with track_run_control(control.graph_control):
            async with asyncio.timeout(effective_timeout):
                async for namespace, update in agent.astream(
                    {"messages": [HumanMessage(content=instruction.strip())]},
                    config,
                    **stream_kwargs,
                ):
                    control.check()
                    progress.consume(namespace, update)
                # 检查真实 checkpoint 状态；未知类型的中断也不视为成功。
                state = await agent.aget_state(config)
                if state.interrupts or state.next:
                    raise TaskExecutionError(
                        "interaction_required", "任务需要人工交互，无法无人值守完成。"
                    )
                if not progress.complete_answer or not progress.text.strip():
                    raise TaskExecutionError("empty_result", "任务未生成可用文字结果。")
    except GraphDrained:
        control.stop()
        if control.stop_reason == "user_cancel":
            status, code, error = (
                "cancelled",
                "cancelled",
                "本地执行已确认停止；已发出的远端请求可能仍在处理。",
            )
        else:
            status, code, error = (
                "cancelled",
                "cancelled",
                "服务正在优雅停服，当前任务已在安全断点保存并停止。",
            )
    except asyncio.CancelledError:
        control.stop()
        status, code, error = (
            "cancelled",
            "cancelled",
            "本地执行已确认停止；已发出的远端请求可能仍在处理。",
        )
    except TimeoutError:
        control.stop()
        status, code, error = "failed", "execution_timeout", "任务执行超过时限。"
    except TaskExecutionError as exc:
        control.stop()
        status, code, error = "failed", exc.code, str(exc)
    except ModelCallLimitExceededError:
        control.stop()
        status, code, error = "failed", "model_limit", "任务模型调用次数已达上限。"
    except ToolCallLimitExceededError:
        control.stop()
        status, code, error = "failed", "tool_limit", "任务工具调用次数已达上限。"
    except ContextOverflowError:
        control.stop()
        status, code, error = (
            "failed",
            "context_limit",
            "任务上下文超过模型窗口，请缩小任务范围或使用更大窗口模型。",
        )
    except ModelRefusalError:
        control.stop()
        status, code, error = (
            "failed",
            "model_refusal",
            execution_error_message("model_refusal") or "模型拒绝了本次请求，请调整任务要求后重试。",
        )
    except ModelInvocationError as exc:
        control.stop()
        logger.warning(
            "run_id=%s stage=execute_task_agent error_type=%s",
            run_id,
            type(exc.__cause__ or exc).__name__,
        )
        status, code, error = (
            "failed",
            "model_execution_failed",
            "模型调用失败，请检查模型服务与当前配置。",
        )
    except Exception as exc:
        control.stop()
        logger.warning(
            "run_id=%s stage=execute_task_agent error_type=%s",
            run_id,
            type(exc).__name__,
        )
        # 不把模型、数据库、HTTP 异常原文转入结果或日志。
        status, code, error = (
            "failed",
            "execution_failed",
            "任务执行失败，请检查模型和当前授权配置。",
        )
    return TaskOutcome(status, progress.text, status != "succeeded", code, error)
