"""把 Deep Agents 流转换成 Web 可消费的结构化事件。

Deep Agents 的 v3 流协议把协调 Agent、工具调用和命名子 Agent 拆成了
可独立消费的投影。这里把这些投影收敛成稳定的应用事件，Web 层不需要依赖
LangChain 的前端 SDK，也不需要理解 ``AsyncGraphRunStream`` 的内部结构。
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncIterator
from functools import partial
from time import perf_counter
from typing import Any

from langchain_core.runnables.config import merge_configs
from langgraph.stream import CustomTransformer

from melonclaw.core.genui_catalog import GENUI_REJECTED_MARKER, GENUI_TOOL_NAMES
from melonclaw.core.model_usage import ModelUsageCallback
from melonclaw.core.run_control import accepts_control_kwarg, track_run_control
from melonclaw.output.assistant_steps import AssistantStepAccumulator
from melonclaw.output.content import content_to_text
from melonclaw.output.formatting import (
    _decode_tool_args,
    _preview,
    sanitize_text,
)
from melonclaw.output.knowledge_sources import knowledge_tool_metadata
from melonclaw.output.model_activity import model_text_with_activity
from melonclaw.output.ui_specs import (
    GenUIArtifactCollector,
    GenUIArtifactTransformer,
)

DISPLAY_EVENT_TYPES = frozenset(
    {
        "model_usage",
        "context_usage",
        "subagent_started",
        "subagent_text",
        "subagent_tool_call",
        "subagent_tool_result",
        "subagent_completed",
        "subagent_failed",
    }
)


def _scope_id(namespace: tuple[str, ...]) -> str:
    """为一个 v3 命名空间生成稳定、可安全放进 DOM 的 ID。"""

    return "subagent:" + "/".join(namespace)


def _scope_fields(scope: dict[str, Any]) -> dict[str, Any]:
    """返回所有子 Agent 事件都共用的关联字段。"""

    namespace = tuple(scope.get("namespace", ()))
    return {
        "subagent_id": scope["subagent_id"],
        "subagent_name": scope.get("name") or "general-purpose",
        "namespace": list(namespace),
        "parent_call_id": scope.get("parent_call_id"),
        "parent_subagent_id": _scope_id(namespace[:-1]) if len(namespace) > 1 else None,
    }


def _parent_call_id(handle: Any) -> str | None:
    cause = getattr(handle, "cause", None)
    if isinstance(cause, dict):
        value = cause.get("tool_call_id")
        return str(value) if value else None
    value = getattr(cause, "tool_call_id", None)
    return str(value) if value else None


async def _consume_run_phases(
    scope_stream: Any,
    output: asyncio.Queue[dict[str, Any] | BaseException | object],
    *, child: bool = False,
) -> None:
    """只接受根命名空间的工具选择阶段，不转发任意 custom 载荷。"""

    async for event in scope_stream.extensions["custom"]:
        if not isinstance(event, dict):
            continue
        if event.get("type") == "context_usage":
            keys = ("estimated_input_tokens", "context_window", "summary_trigger_tokens")
            if all(isinstance(event.get(k), int) and event[k] >= 0 for k in keys):
                await output.put({"type": "context_usage", "scope": "subagent" if child else "main",
                                  **{k: event[k] for k in keys}})
            continue
        if child:
            continue
        if event.get("type") == "run_activity":
            if event.get("kind") == "selection" and event.get("status") in ("started", "completed"):
                safe = {"type": "run_activity", "id": str(event.get("id", ""))[:64],
                        "kind": "selection", "status": event["status"]}
                if isinstance(event.get("duration_ms"), int) and event["duration_ms"] >= 0:
                    safe["duration_ms"] = event["duration_ms"]
                if event.get("outcome") in ("selected", "degraded"):
                    safe["outcome"] = event["outcome"]
                await output.put(safe)
            continue
        if event.get("type") != "run_phase":
            continue
        phase = event.get("phase")
        if phase in ("selecting_tools", "waiting_model"):
            await output.put({"type": "run_phase", "phase": phase})


def _tool_output_text(value: Any) -> str:
    """从 ToolCallStream 的 output/Command 中提取适合浏览器展示的文本。"""

    if value is None:
        return "<无文本输出>"
    update = getattr(value, "update", None)
    if isinstance(update, dict):
        return _tool_output_text(update)
    if isinstance(value, dict):
        for key in ("messages", "output", "content", "result"):
            if key in value:
                text = _tool_output_text(value[key])
                if text != "<无文本输出>":
                    return text
        return _preview(value)
    if isinstance(value, (list, tuple)):
        parts = [_tool_output_text(item) for item in value]
        parts = [part for part in parts if part != "<无文本输出>"]
        return "\n".join(parts) if parts else "<无文本输出>"
    content = getattr(value, "content", None)
    if content is not None:
        text = content_to_text(content)
        return _preview(text) if text else "<无文本输出>"
    text = content_to_text(value)
    return _preview(text) if text else _preview(value)


async def _consume_messages(
    scope_stream: Any,
    scope: dict[str, Any] | None,
    output: asyncio.Queue[dict[str, Any] | BaseException | object],
    projector: AssistantStepAccumulator | None = None,
) -> None:
    """消费一个命名空间中的模型文本投影。"""

    async for message_stream in scope_stream.messages:
        model_started = perf_counter()
        timings: dict[str, int] = {}
        if scope is None:
            await output.put({"type": "run_phase", "phase": "waiting_model"})
            if projector is None:
                async for _, delta in model_text_with_activity(message_stream, output, report_activity=True):
                    text = content_to_text(delta)
                    if text:
                        await output.put({"type": "text", "text": sanitize_text(text)})
                continue
            source_message_id = str(getattr(message_stream, "id", None) or "") or None
            started = projector.start_step(source_message_id=source_message_id)
            await output.put(started)
            step_id = str(started["step"]["id"])
            await output.put({"type": "run_activity", "id": step_id, "kind": "model", "status": "started"})
        else:
            step_id = ""
        chunks: list[str] = []
        async for kind, delta in model_text_with_activity(message_stream, output, report_activity=scope is None):
            text = content_to_text(delta)
            if not text:
                continue
            chunks.append(text)
            timings.setdefault(f"first_{kind}_ms", int((perf_counter() - model_started) * 1000))
            if scope is None:
                event = projector.project_text_delta(step_id, text, kind=kind)
                if event is not None:
                    await output.put(event)
            else:
                await output.put(
                    {
                        "type": "subagent_text",
                        **_scope_fields(scope),
                        "text": sanitize_text(text),
                        "content_kind": kind,
                    }
                )

        # 非流式 provider 可能只在最终 message 中提供正文；不要让它在前端
        # 看起来像“子 Agent 没有输出”。仅在没有任何 delta 时补发一次。
        try:
            raw_output = message_stream.output
            message = await raw_output if inspect.isawaitable(raw_output) else raw_output
        except Exception:  # noqa: BLE001 - provider output is optional fallback
            message = None
        if scope is None:
            raw_tool_calls = getattr(message, "tool_calls", None) if message is not None else None
            full_content = getattr(message, "content_blocks", getattr(message, "content", "")) if message is not None else ""
            if isinstance(message, dict):
                raw_tool_calls = message.get("tool_calls")
                full_content = message.get("content", "")
            tool_calls = [
                ({**call, "args": None} if call.get("name") in GENUI_TOOL_NAMES else call)
                for call in (raw_tool_calls or []) if isinstance(call, dict)
            ]
            for event in projector.complete_step(
                step_id,
                content=full_content,
                tool_calls=tool_calls,
            ):
                await output.put(event)
            await output.put({"type": "run_activity", "id": step_id, "kind": "model", "status": "completed",
                              "duration_ms": int((perf_counter() - model_started) * 1000), **timings})
        elif not chunks:
            text = content_to_text(getattr(message, "content", ""))
            if text:
                await output.put(
                    {
                        "type": "subagent_text",
                        **_scope_fields(scope),
                        "text": sanitize_text(text),
                    }
                )


async def _consume_tool_calls(
    scope_stream: Any,
    scope: dict[str, Any] | None,
    output: asyncio.Queue[dict[str, Any] | BaseException | object],
    projector: AssistantStepAccumulator | None = None,
    genui_collector: GenUIArtifactCollector | None = None,
) -> None:
    """消费一个命名空间中的工具调用生命周期。"""

    pending: set[asyncio.Task[None]] = set()
    try:
        async for call in scope_stream.tool_calls:
            task = asyncio.create_task(
                _consume_tool_call(call, scope, output, projector, genui_collector)
            )
            pending.add(task)
        if pending:
            await asyncio.gather(*pending)
    finally:
        for task in pending:
            if not task.done():
                task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


async def _consume_tool_call(
    call: Any,
    scope: dict[str, Any] | None,
    output: asyncio.Queue[dict[str, Any] | BaseException | object],
    projector: AssistantStepAccumulator | None,
    genui_collector: GenUIArtifactCollector | None = None,
) -> None:
    """独立排空一项工具结果，快工具不等待同批慢工具。"""

    raw_call_id = getattr(call, "tool_call_id", None) or "unknown"
    started = perf_counter()
    call_id = str(raw_call_id)
    name = sanitize_text(str(getattr(call, "tool_name", None) or "unknown"))
    if scope is None:
        if projector is None:
            raise RuntimeError("根 Agent 工具投影器未初始化。")
        args = getattr(call, "input", None)
        is_genui = name in GENUI_TOOL_NAMES
        ui_title: str | None = None
        safe_args_preview: str | None = None
        if is_genui:
            decoded_args = _decode_tool_args(args)
            if isinstance(decoded_args, dict) and GENUI_REJECTED_MARKER in decoded_args:
                safe_args_preview = "[参数已脱敏拒绝]"
                ui_title = None
            else:
                ui_title = (
                    (genui_collector.ui_title(call_id) if genui_collector is not None else None)
                )
        call_event = projector.project_tool_call(
            call_id=call_id,
            name=name,
            batch_index=getattr(call, "index", None),
            args=None if is_genui else args,
            args_preview=safe_args_preview,
            ui_title=ui_title,
        )
        if call_event is not None:
            await output.put(call_event)
        try:
            async for _ in call.output_deltas:
                pass
        except Exception as exc:  # noqa: BLE001 - 结果事件仍需告知前端
            if is_genui and genui_collector is not None:
                genui_collector.pop(call_id)
            emitted = projector.project_tool_result_events(
                call_id=call_id,
                result=str(exc),
                status="failed",
                error=str(exc),
                duration_ms=int((perf_counter() - started) * 1000),
            )
        else:
            duration_ms = int((perf_counter() - started) * 1000)
            if is_genui:
                record = genui_collector.pop(call_id) if genui_collector is not None else None
                raw_output_text = _tool_output_text(getattr(call, "output", None))
                if call.error:
                    emitted = projector.project_tool_result_events(
                        call_id=call_id,
                        result=call.error,
                        status="failed",
                        error=str(call.error),
                        duration_ms=duration_ms,
                    )
                elif record is not None and record.raw_status in {"error", "tool_error"}:
                    err_text = record.error_summary or raw_output_text
                    emitted = projector.project_tool_result_events(
                        call_id=call_id,
                        result=err_text,
                        status="failed",
                        error=err_text,
                        duration_ms=duration_ms,
                    )
                elif record is not None and record.raw_status == "success" and record.ui_spec is not None:
                    emitted = projector.project_tool_result_events(
                        call_id=call_id,
                        result=raw_output_text,
                        status="completed",
                        duration_ms=duration_ms,
                        ui_title=record.ui_title or ui_title,
                        ui_spec=record.ui_spec,
                    )
                else:
                    fault = (
                        record.error_summary
                        if record is not None and record.error_summary
                        else "GENUI_PROJECTION_MISSING_SPEC: 可视化界面配置投影失败，未生成可保存卡片。"
                    )
                    emitted = projector.project_tool_result_events(
                        call_id=call_id,
                        result=fault,
                        status="failed",
                        error=fault,
                        duration_ms=duration_ms,
                    )
            else:
                emitted = projector.project_tool_result_events(
                    call_id=call_id,
                    result=call.error or _tool_output_text(getattr(call, "output", None)),
                    status="failed" if call.error else "completed",
                    error=str(call.error) if call.error else None,
                    duration_ms=duration_ms,
                    **(knowledge_tool_metadata(name, getattr(call, "output", None)) if not call.error else {}),
                )
        for result_event in emitted:
            await output.put(result_event)
        return
    call_key = f"id:{call_id}" if scope is None else f"{scope['subagent_id']}:id:{call_id}"
    fields = {} if scope is None else _scope_fields(scope)
    event_type = "tool_call" if scope is None else "subagent_tool_call"
    result_type = "tool_result" if scope is None else "subagent_tool_result"
    await output.put(
        {
            "type": event_type,
            "call_key": call_key,
            "call_id": call_id,
            "name": name,
            "status": "started",
            **fields,
        }
    )
    args = getattr(call, "input", None)
    if args is not None:
        await output.put(
            {
                "type": event_type,
                "call_key": call_key,
                "call_id": call_id,
                "name": name,
                "status": "args",
                "args": _preview(_decode_tool_args(args)),
                **fields,
            }
        )
    try:
        # output_deltas 会在工具完成时关闭；即使没有增量，也必须排空它，
        # 否则 ToolCallStream 的 output 还没有被填充。
        async for _ in call.output_deltas:
            pass
    except Exception as exc:  # noqa: BLE001 - 结果事件仍需告知前端
        await output.put(
            {
                "type": result_type,
                "call_key": call_key,
                "call_id": call_id,
                "name": name,
                "content": sanitize_text(str(exc)),
                "status": "failed",
                **fields,
            }
        )
        return
    content = call.error or _tool_output_text(getattr(call, "output", None))
    await output.put(
        {
            "type": result_type,
            "call_key": call_key,
            "call_id": call_id,
            "name": name,
            "content": sanitize_text(str(content)),
            "status": "failed" if call.error else "completed",
            **(knowledge_tool_metadata(name, getattr(call, "output", None)) if not call.error else {}),
            **fields,
        }
    )

async def _consume_scope(
    handle: Any,
    scope: dict[str, Any],
    output: asyncio.Queue[dict[str, Any] | BaseException | object],
) -> None:
    """递归消费一个子 Agent 及其可能继续委派的子 Agent。"""

    tasks = [
        asyncio.create_task(_consume_messages(handle, scope, output)),
        asyncio.create_task(_consume_tool_calls(handle, scope, output)),
        asyncio.create_task(_consume_subagents(handle, output)),
        asyncio.create_task(_consume_run_phases(handle, output, child=True)),
    ]
    errors: list[BaseException] = []
    try:
        results = await asyncio.gather(*tasks, return_exceptions=True)
        errors = [result for result in results if isinstance(result, BaseException)]
        status = "failed" if errors or getattr(handle, "status", None) == "failed" else "completed"
        event: dict[str, Any] = {
            "type": "subagent_failed" if status == "failed" else "subagent_completed",
            **_scope_fields(scope),
            "status": status,
        }
        error = getattr(handle, "error", None) or (str(errors[0]) if errors else None)
        if error:
            event["error"] = sanitize_text(str(error))
        await output.put(event)
        if errors:
            raise errors[0]
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _consume_subagents(
    scope_stream: Any,
    output: asyncio.Queue[dict[str, Any] | BaseException | object],
) -> None:
    """发现并递归消费当前命名空间直接启动的子 Agent。"""

    child_tasks: list[asyncio.Task[None]] = []
    subagents = getattr(scope_stream, "subagents", None)
    if subagents is None:
        return
    async for handle in subagents:
        namespace = tuple(getattr(handle, "path", ()) or ())
        if not namespace:
            continue
        scope = {
            "subagent_id": _scope_id(namespace),
            "name": getattr(handle, "name", None) or getattr(handle, "graph_name", None),
            "namespace": namespace,
            "parent_call_id": _parent_call_id(handle),
        }
        await output.put(
            {
                "type": "subagent_started",
                **_scope_fields(scope),
                "status": "running",
            }
        )
        child_tasks.append(asyncio.create_task(_consume_scope(handle, scope, output)))
    if child_tasks:
        results = await asyncio.gather(*child_tasks, return_exceptions=True)
        errors = [result for result in results if isinstance(result, BaseException)]
        if errors:
            raise errors[0]


async def _iter_v3_research_events(
    agent: Any,
    agent_input: Any,
    config: dict[str, Any],
    *,
    context: Any | None = None,
    assistant_message_id: str | None = None,
    run_id: str | None = None,
    assistant_steps: list[dict[str, Any]] | None = None,
    projector: AssistantStepAccumulator | None = None,
    run_control: Any | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """使用 Deep Agents/LangGraph v3 投影并发消费根 Agent 与子 Agent。"""

    end_marker = object()
    queue: asyncio.Queue[dict[str, Any] | BaseException | object] = asyncio.Queue()
    if getattr(agent, "melonclaw_usage_enabled", False):
        callback = ModelUsageCallback(queue.put_nowait, model_id=getattr(context, "model_id", ""))
        config = merge_configs(config, {"callbacks": [callback]})
    preflight_queue: asyncio.Queue[tuple[str, str] | None] = asyncio.Queue()
    genui_collector = GenUIArtifactCollector(preflight_queue=preflight_queue)
    with track_run_control(run_control) as active_control:
        stream_kwargs: dict[str, Any] = {
            "config": config,
            "version": "v3",
            "transformers": [
                CustomTransformer,
                partial(GenUIArtifactTransformer, collector=genui_collector),
            ],
        }
        if context is not None:
            stream_kwargs["context"] = context
        if accepts_control_kwarg(agent.astream_events):
            stream_kwargs["control"] = active_control
        stream_result = agent.astream_events(agent_input, **stream_kwargs)
        stream = await stream_result if inspect.isawaitable(stream_result) else stream_result

        if projector is None:
            projector = AssistantStepAccumulator(
                message_id=assistant_message_id or "assistant",
                run_id=run_id or assistant_message_id or "run",
                steps=assistant_steps,
            )

        async def _drain_preflight_rejections() -> None:
            while True:
                item = await preflight_queue.get()
                if item is None:
                    break
                call_id, reason = item
                if call_id not in genui_collector.raw_results:
                    for ev in projector.project_tool_result_events(
                        call_id=call_id, status="failed", result=reason, error=reason
                    ):
                        await queue.put(ev)

        root_tasks = [
            asyncio.create_task(_consume_messages(stream, None, queue, projector)),
            asyncio.create_task(_consume_tool_calls(stream, None, queue, projector, genui_collector)),
            asyncio.create_task(_consume_subagents(stream, queue)),
            asyncio.create_task(_consume_run_phases(stream, queue)),
        ]
        preflight_task = asyncio.create_task(_drain_preflight_rejections())

        async def supervise() -> None:
            try:
                results = await asyncio.gather(*root_tasks, return_exceptions=True)
                preflight_queue.put_nowait(None)
                await asyncio.gather(preflight_task, return_exceptions=True)
                errors = [result for result in results if isinstance(result, BaseException)]
                if errors:
                    await queue.put(errors[0])
            finally:
                for task in (*root_tasks, preflight_task):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*root_tasks, preflight_task, return_exceptions=True)
                await queue.put(end_marker)

        supervisor = asyncio.create_task(supervise())
        try:
            while True:
                item = await queue.get()
                if item is end_marker:
                    break
                if isinstance(item, BaseException):
                    raise item
                yield item
            await supervisor
        finally:
            if not supervisor.done():
                supervisor.cancel()
                await asyncio.gather(supervisor, return_exceptions=True)
        await asyncio.gather(supervisor, return_exceptions=True)
        abort = getattr(stream, "abort", None)
        if abort is not None:
            await abort()


async def iter_research_events(
    agent: Any,
    agent_input: Any,
    config: dict[str, Any],
    *,
    context: Any | None = None,
    assistant_message_id: str | None = None,
    run_id: str | None = None,
    assistant_steps: list[dict[str, Any]] | None = None,
    projector: AssistantStepAccumulator | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """将模型消息、工具调用和工具结果转换为安全的结构化事件。

    事件只包含已经经过长度限制和敏感信息脱敏的展示文本。这样 Web 层不需要
    理解 LangChain 的具体消息类型，也不会把工具参数原样发给浏览器。
    """

    # 当前 Deep Agents 版本统一使用 v3 投影；不再维护旧的 v2 消息流适配器。
    async for event in _iter_v3_research_events(
        agent,
        agent_input,
        config,
        context=context,
        assistant_message_id=assistant_message_id,
        run_id=run_id,
        assistant_steps=assistant_steps,
        projector=projector,
    ):
        yield event
