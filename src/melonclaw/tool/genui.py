"""普通聊天主 Agent 按需加载的统一 GenUI 渲染工具。"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from langchain.tools import ToolRuntime, tool
from langchain_core.tools import BaseTool, ToolException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from melonclaw.core.genui_catalog import (
    GENUI_REJECTED_MARKER,
    MAX_CARD_BYTES,
    MAX_ERROR_ISSUES,
    RENDER_UI_TOOL_NAME,
    GenUIMessageBudget,
    GenUIValidationError,
    build_ui_spec,
    compact_json_bytes,
    describe_genui_tool,
    format_render_ui_receipt,
    validate_ui_spec,
)
from melonclaw.core.genui_guard import contains_secret_or_unsafe_genui_args
from melonclaw.core.tool_redaction import (
    build_tool_result_secret_detector,
    redact_json_value,
)


class RenderUIArgs(BaseModel):
    """GenUI 工具的扁平通用参数；组件规则归 core/genui_catalog.py 校验。"""

    model_config = ConfigDict(
        extra="forbid",
        arbitrary_types_allowed=True,
        hide_input_in_errors=True,
    )
    runtime: ToolRuntime[Any]
    title: str = Field(min_length=1, max_length=120)
    root: str = Field(min_length=1, max_length=64, description="入口元素 ID，必须等于 elements 中已经定义的一个键。")
    elements: dict[str, dict[str, Any]] = Field(description="所有节点的平铺字典，由元素 ID 索引。包含根节点和每个 children 引用的节点。")
    state: dict[str, Any] | None = None
    submit: dict[str, Any] | None = None


def _format_pydantic_validation_error(exc: ValidationError) -> str:
    """将 Pydantic 校验错误收敛为稳定错误码与最多 8 条安全路径，绝不回显原始输入值。"""

    paths: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err.get("loc", ()) if part != "runtime") or "args"
        if GENUI_REJECTED_MARKER in loc:
            input_val = err.get("input")
            if isinstance(input_val, Mapping) and input_val.get(GENUI_REJECTED_MARKER) == "GENUI_PAYLOAD_TOO_LARGE":
                return "GENUI_PAYLOAD_TOO_LARGE: 工具参数超过 128 KiB 安全上限，已拒绝。"
            return "GENUI_REDACTED_INPUT: 工具参数包含受保护凭据或超出安全限制，已拒绝。"
        err_type = str(err.get("type") or "invalid")
        if err_type == "extra_forbidden":
            hint = "不允许的字段"
        elif err_type == "missing":
            hint = "缺少必填字段"
        elif err_type.startswith("string"):
            hint = "字符串格式或长度无效"
        elif err_type.startswith("dict"):
            hint = "必须为对象"
        else:
            hint = "字段类型或值无效"
        entry = f"{loc}: {hint}"
        if entry not in paths:
            paths.append(entry)
        if len(paths) >= MAX_ERROR_ISSUES:
            break
    if not paths:
        return "GENUI_VALIDATION_ERROR: 参数校验失败，请核对 title/root/elements 结构。"
    return f"GENUI_VALIDATION_ERROR: 参数校验失败（{'; '.join(paths)}）"


def _budget_error_message(code: str) -> str:
    if code == "GENUI_PAYLOAD_TOO_LARGE":
        return f"GENUI_PAYLOAD_TOO_LARGE: 单张卡片超过上限（{MAX_CARD_BYTES // 1024} KiB），请精简数据行数或文字后重试。"
    if code == "GENUI_ID_CONFLICT":
        return "GENUI_ID_CONFLICT: 卡片编号与本消息已接收卡片冲突，未覆盖已有卡片。"
    return "GENUI_BUDGET_EXCEEDED: 本条消息的可视化卡片数量或总大小已达上限（最多 3 张且合计不超过 224 KiB），请改用文字或文件补充。"


def build_genui_tools(
    *,
    known_secrets: Iterable[str] = (),
) -> list[BaseTool]:
    """构造普通聊天主 Agent 按需使用的统一 GenUI 工具（子 Agent/后台/PTC 禁用）。"""

    detector = build_tool_result_secret_detector(known_secrets)

    @tool(
        RENDER_UI_TOOL_NAME,
        args_schema=RenderUIArgs,
        description=describe_genui_tool(),
        response_format="content_and_artifact",
    )
    def render_ui(
        title: str,
        root: str,
        elements: dict[str, dict[str, Any]],
        state: dict[str, Any] | None = None,
        submit: dict[str, Any] | None = None,
        *,
        runtime: ToolRuntime[Any],
    ) -> tuple[str, dict[str, Any]]:
        raw_args: dict[str, Any] = {
            "title": title,
            "root": root,
            "elements": elements,
        }
        if state is not None:
            raw_args["state"] = state
        if submit is not None:
            raw_args["submit"] = submit

        # 防旁路校验：即使调用方绕过 wrap_model_call，工具入口仍执行敏感值与体积检查。
        unsafe, reason_code = contains_secret_or_unsafe_genui_args(raw_args, detector=detector)
        if unsafe:
            code = reason_code or "GENUI_REDACTED_INPUT"
            if code == "GENUI_PAYLOAD_TOO_LARGE":
                raise ToolException(
                    "GENUI_PAYLOAD_TOO_LARGE: 工具参数超过 128 KiB 上限，请精简数据后重试。"
                )
            raise ToolException(
                "GENUI_REDACTED_INPUT: 工具参数包含受保护凭据或敏感字段，已拒绝。请移除敏感内容后重试。"
            )

        try:
            validated = validate_ui_spec(raw_args)
        except GenUIValidationError as exc:
            raise ToolException(exc.format_message()) from None

        context = getattr(runtime, "context", None)
        tool_call_id = str(getattr(runtime, "tool_call_id", "") or "call")
        assistant_message_id = str(
            getattr(context, "assistant_message_id", "")
            or getattr(context, "run_id", "")
            or "assistant"
        )

        ui_spec = build_ui_spec(
            assistant_message_id,
            tool_call_id,
            title=validated["title"],
            spec=validated["spec"],
            mode=validated["mode"],
            submit=validated.get("submit"),
        )
        redacted_spec, _ = redact_json_value(ui_spec, detector=detector)
        if not isinstance(redacted_spec, Mapping):
            raise ToolException("GENUI_REDACTED_INPUT: 卡片脱敏后结构无效，已拒绝。")
        final_spec = dict(redacted_spec)

        budget = getattr(context, "genui_budget", None)
        if isinstance(budget, GenUIMessageBudget):
            accepted, reject_code = budget.reserve(tool_call_id, final_spec)
            if not accepted:
                raise ToolException(_budget_error_message(reject_code or "GENUI_BUDGET_EXCEEDED"))
        elif compact_json_bytes(final_spec) > MAX_CARD_BYTES:
            raise ToolException(_budget_error_message("GENUI_PAYLOAD_TOO_LARGE"))

        receipt = format_render_ui_receipt(str(final_spec["ui_id"]), str(final_spec["title"]))
        return receipt, final_spec

    render_ui.handle_tool_error = True
    render_ui.handle_validation_error = _format_pydantic_validation_error
    return [render_ui]
