"""Web Human-in-the-Loop 审批与恢复逻辑。"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from langchain.agents.middleware import InterruptOnConfig
from langgraph.types import Command

from melonclaw.output.formatting import sanitize_text
from melonclaw.repository.errors import UserInteractionAnswerError
from melonclaw.tool.user_input import (
    USER_INPUT_KIND,
    USER_INPUT_SCHEMA_VERSION,
    normalize_user_answer_batch,
    normalize_user_question_batch,
)

# write_file / edit_file / delete 免逐次审批，仍受文件路径与权限规则约束。
# 此清单由主 Agent 与通用子 Agent 共用，不扩大 Interpreter/PTC 能力。
# knowledge 查询工具每次重验当前用户、本轮选择与ACL，只读且限长，免审批；不进入PTC。
SENSITIVE_TOOL_INTERRUPTS: dict[str, InterruptOnConfig] = {}
SENSITIVE_TOOL_INTERRUPTS["confirm_skill_install"] = InterruptOnConfig(
    allowed_decisions=["approve", "reject"],
    description=(
        "请确认 Skill 的名称、来源、安装范围和启用选项。个人资源仅自己可用；"
        "共享资源启用后对全员开放。只安装时保持停用。"
        "来源与内容摘要将在提交时再次核验；不会执行包内脚本。"
    ),
)
SENSITIVE_TOOL_INTERRUPTS["confirm_skill_batch"] = InterruptOnConfig(
    allowed_decisions=["approve", "reject"],
    description="确认批量技能的逐项新增/更新、来源、范围、内容摘要和启用状态；逐项提交，失败项单独重试，不执行脚本。",
)
# prepare_skill_batch 仅有界下载校验暂存，免审批；confirm_skill_batch 必须审批，均不进 PTC。
SENSITIVE_TOOL_INTERRUPTS["test_mcp_install"] = InterruptOnConfig(
    allowed_decisions=["approve", "reject"],
    description="确认向清单中的 MCP 地址发送连接请求和已提供凭据；仅发现工具，不调用工具。",
)
SENSITIVE_TOOL_INTERRUPTS["confirm_mcp_install"] = InterruptOnConfig(
    allowed_decisions=["approve", "reject"],
    description="确认 MCP 新增/更新操作、目标版本、变更字段、脱敏连接地址、真实范围及工具权限。更新保留省略字段，下一条消息生效；保存不代表连接测试通过。",
)
SENSITIVE_TOOL_INTERRUPTS["confirm_environment_change"] = InterruptOnConfig(
    allowed_decisions=["approve", "reject"],
    description="确认环境变量名称、操作与作用域；系统共享影响所有使用者，个人仅自己。值不回显，下一轮生效。",
)
# prepare_environment_change 仅准备当前真实消息绑定的不可变草稿，无有效配置写入，免审批。
# confirm_environment_change 发布配置必须审批；两工具仅主聊天 Agent 开放，不进入 PTC。
# internet_search 与 web_fetch 基于 DeepSeek Search & Fetch API，仅执行无写入副作用的
# 公开网页搜索与单页 Markdown 读取；web_fetch 校验公网 HTTP(S) URL 并拒绝凭据、本地与内网地址，
# 服务端统一注入 DEEPSEEK_API_KEY 且脱敏错误，因此免逐次审批并允许进入 Interpreter PTC。
# complete_task 仅设置当前无人值守运行的内存完成标志；最终正文成功提交且任务版本
# 未改变时，执行器在同一事务暂停本任务，无外部写权限，不进入 HITL/PTC。
# read_task_history 仅查询当前身份、本任务、本轮已绑定的历史，最多返回 8000 字符；
# 无外部写入，不进入审批清单或 PTC，工具不能指定用户/租户/会话。
# configure_task 在用户明确要求时配置其当前普通会话绑定的任务；仅主 Agent 开放。
# 服务端重新校验用户/租户/真实消息/会话、版本与幂等键，不接受任意目标编号，不立即运行，
# 不扩大后台权限。以当前会话范围的受控写入边界执行，不增加 HITL；不进入子 Agent/PTC。
# prepare_mcp_install 仅暂存受控草稿、不访问远端或发布资源，无需逐次审批。
# MCP 安装、测试与准备均不进入 PTC；测试会发送凭据，安装会写入数据库。
# 已启用且白名单允许的外部 MCP 工具免逐次审批，不动态加入本清单，也不进入 PTC。
# 调用权限由 MCP 配置作用域、启用状态、工具白名单及远端凭据限制；ask_user 不用于批准调用。
# 后台 ls/read_file 仅访问服务端筛选的当前有效 Skill；只读、路径逐层拒绝符号链接，
# 不进入 HITL/PTC。后台 find_tools/list_mcp_tools 仅操作当前授权目录，沿用只读免审批边界；
# 后台 MCP 同样由启用状态与白名单授权，不装配安装/管理/提问工具，不自动批准中断。
# prepare_skill_creation 不进审批：仅在受控 tmp 暂存至多 32 文件/64000 字节，
# 不发布有效资源、不执行代码。正式保存仍由 confirm_skill_install 审批，两者不进 PTC。
# render_ui 仅校验受控 UI Spec 并返回脱敏卡片 artifact，无外部写入、
# 文件/Shell/网络副作用；仅向普通聊天主 Agent 按需开放，免逐次审批，不触发 interrupt()，
# 不替代 ask_user 或敏感动作审批，禁止进入子 Agent、无人值守任务或 PTC。
# TODO(sandbox): 沙箱落地后恢复 execute 审批。过渡期 execute 免审批，
# 仅限本机单用户 127.0.0.1 开发使用；LocalShellBackend 不是安全沙箱。


async def aget_pending_approval(
    agent: Any,
    config: dict[str, Any],
) -> list[dict[str, Any]] | None:
    """异步读取 Checkpoint 中待处理的工具审批。"""

    snapshot = await agent.aget_state(config)
    pending = _pending_from_snapshot(snapshot)
    approvals = [item for item in pending or [] if item.get("kind") == "tool_approval"]
    return approvals or None


async def aget_pending_interaction(
    agent: Any,
    config: dict[str, Any],
) -> list[dict[str, Any]] | None:
    """异步读取 Checkpoint 中待处理的审批或用户问题。"""

    snapshot = await agent.aget_state(config)
    return _pending_from_snapshot(snapshot)


def _pending_from_snapshot(snapshot: Any) -> list[dict[str, Any]] | None:
    pending: list[dict[str, Any]] = []
    for interrupt in getattr(snapshot, "interrupts", ()) or ():
        value = getattr(interrupt, "value", None)
        if not isinstance(value, Mapping):
            continue
        if isinstance(value.get("action_requests"), list):
            kind = "tool_approval"
        elif value.get("kind") == USER_INPUT_KIND:
            kind = USER_INPUT_KIND
        else:
            continue
        interrupt_id = getattr(interrupt, "id", None)
        if not interrupt_id:
            raise ValueError("Checkpoint interrupt 缺少真实 ID，无法安全恢复。")
        pending.append({**dict(value), "kind": kind, "id": str(interrupt_id)})
    return pending or None


def _pending_requests(request: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """校验当前 Checkpoint interrupt 列表。"""

    if not isinstance(request, list) or any(
        not isinstance(item, Mapping) for item in request
    ):
        raise ValueError("HITL 请求格式无效。")
    return [dict(item) for item in request]


def approval_batch_id_for(request: list[dict[str, Any]], *, assistant_message_id: str) -> str:
    """为当前助手消息和 interrupt 集合生成稳定的审批批次 ID。

    审批卡片可能在浏览器刷新后重新从 Checkpoint 构造，因此不能在每次
    序列化时使用随机 UUID。把助手消息 ID 和当前 interrupt ID 集合纳入
    UUID5 后，同一批审批在刷新前后保持一致，下一批审批则会得到新 ID。
    """

    pending = _pending_requests(request)
    interrupt_ids = [str(item.get("id", "")) for item in pending]
    if not interrupt_ids or any(not interrupt_id for interrupt_id in interrupt_ids):
        raise ValueError("审批请求缺少 interrupt ID。")
    seed = ":".join(
        [
            "melonclaw:approval-batch",
            str(assistant_message_id),
            *sorted(interrupt_ids),
        ]
    )
    return str(uuid5(NAMESPACE_URL, seed))


def _pretty(value: Any) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, indent=2, default=str)
    except (TypeError, ValueError):
        text = str(value)
    return sanitize_text(text)


def serialize_pending_approval(
    request: list[dict[str, Any]],
    *,
    approval_batch_id: str | None = None,
    assistant_message_id: str | None = None,
) -> dict[str, Any]:
    """生成可发给浏览器的审批数据，不暴露原始参数中的敏感值。"""

    serialized_interrupts: list[dict[str, Any]] = []
    for pending in _pending_requests(request):
        actions = pending["action_requests"]
        reviews = pending["review_configs"]
        serialized: list[dict[str, Any]] = []
        for index, action in enumerate(actions):
            if not isinstance(action, Mapping):
                continue
            review = reviews[index]
            allowed = review["allowed_decisions"]
            serialized.append(
                {
                    "name": sanitize_text(str(action.get("name", "unknown"))),
                    "description": sanitize_text(str(action.get("description", ""))),
                    "args": _pretty(action.get("args", {})),
                    "allowed_decisions": [str(choice) for choice in allowed],
                }
            )
        serialized_interrupts.append(
            {"id": str(pending.get("id", "")), "actions": serialized}
        )
    result: dict[str, Any] = {"interrupts": serialized_interrupts}
    if approval_batch_id is not None and assistant_message_id is not None:
        result.update(
            {
                "approval_batch_id": str(approval_batch_id),
                "assistant_message_id": str(assistant_message_id),
            }
        )
    return result


def serialize_pending_user_question(
    request: Mapping[str, Any],
    *,
    interaction_id: str,
    assistant_message_id: str,
    expires_at: str,
) -> dict[str, Any]:
    """生成可发给浏览器的问题卡片，不接受模型自带的内部 ID。"""

    payload = normalize_user_question_batch(request.get("questions"))
    questions = [
        {
            "id": sanitize_text(str(question["id"])),
            "question": sanitize_text(str(question["question"])),
            "options": [
                {
                    "id": sanitize_text(str(option["id"])),
                    "label": sanitize_text(str(option["label"])),
                    **(
                        {"description": sanitize_text(str(option["description"]))}
                        if option.get("description")
                        else {}
                    ),
                }
                for option in question["options"]
            ],
            "allow_custom_answer": bool(question["allow_custom_answer"]),
            "multi_select": bool(question["multi_select"]),
        }
        for question in payload["questions"]
    ]
    serialized = {
        "kind": USER_INPUT_KIND,
        "schema_version": USER_INPUT_SCHEMA_VERSION,
        "interaction_id": str(interaction_id),
        "interrupt_id": str(request.get("id", "")),
        "assistant_message_id": str(assistant_message_id),
        "questions": questions,
        "expires_at": expires_at,
    }
    return serialized


def _decision_groups(
    decisions: Any,
    pending: list[dict[str, Any]],
) -> dict[str, Any]:
    """解析当前单 interrupt 平铺或多 interrupt 分组格式。"""

    ids = [str(item.get("id", "")) for item in pending]
    if any(not interrupt_id for interrupt_id in ids):
        raise ValueError("HITL 请求缺少 interrupt ID。")
    if len(set(ids)) != len(ids):
        raise ValueError("HITL 请求包含重复的 interrupt ID。")

    if not isinstance(decisions, list):
        raise ValueError("审批决定必须是列表或按 ID 映射。")
    if len(pending) == 1 and not any(
        isinstance(item, Mapping) and "interrupt_id" in item
        for item in decisions
    ):
        groups = {ids[0]: decisions}
    else:
        groups = {}
        for item in decisions:
            if not isinstance(item, Mapping):
                raise ValueError("审批决定格式无效。")
            interrupt_id = item.get("interrupt_id")
            group = item.get("decisions")
            if not isinstance(interrupt_id, str) or not interrupt_id:
                raise ValueError("多 interrupt 审批必须提供 interrupt_id。")
            if interrupt_id in groups:
                raise ValueError("同一个 interrupt 不能重复提交决定。")
            groups[interrupt_id] = group

    if set(groups) != set(ids):
        raise ValueError("审批决定必须覆盖全部待处理 interrupt，且不能包含未知 ID。")
    return groups


def _normalize_decisions(
    request: Mapping[str, Any],
    decisions: Any,
) -> list[dict[str, Any]]:
    """校验一个 interrupt 的决定数量、权限和编辑工具名。"""

    actions = request["action_requests"]
    reviews = request["review_configs"]
    if not isinstance(decisions, list) or len(decisions) != len(actions):
        raise ValueError("审批决定数量与待审批工具调用数量不一致。")

    normalized: list[dict[str, Any]] = []
    for index, (action, decision) in enumerate(zip(actions, decisions, strict=True)):
        if not isinstance(action, Mapping) or not isinstance(decision, Mapping):
            raise ValueError("审批决定格式无效。")
        review = reviews[index]
        allowed = set(review["allowed_decisions"])
        decision_type = decision.get("type")
        if decision_type not in allowed:
            raise ValueError(f"工具 {action.get('name', 'unknown')} 不允许该审批决定。")

        if decision_type == "approve":
            normalized.append({"type": "approve"})
        elif decision_type == "reject":
            message = decision.get("message", "")
            if not isinstance(message, str):
                raise ValueError("reject 的 message 必须是字符串。")
            normalized.append({"type": "reject", **({"message": message} if message else {})})
        elif decision_type == "edit":
            edited_action = decision.get("edited_action")
            args = edited_action.get("args") if isinstance(edited_action, Mapping) else None
            edited_name = edited_action.get("name") if isinstance(edited_action, Mapping) else None
            if edited_name != action.get("name"):
                raise ValueError("编辑审批参数时不能修改工具名称。")
            if not isinstance(args, dict):
                raise ValueError("edit 的 edited_action.args 必须是 JSON 对象。")
            normalized.append(
                {
                    "type": "edit",
                    "edited_action": {"name": action.get("name", ""), "args": args},
                }
            )
        elif decision_type == "respond":
            message = decision.get("message")
            if not isinstance(message, str) or not message.strip():
                raise ValueError("respond 需要提供结果内容。")
            normalized.append({"type": "respond", "message": message})
        else:
            raise ValueError(f"不支持的审批决定：{decision_type!r}。")
    return normalized


def build_resume_command(
    request: Any,
    decisions: Any,
) -> Command:
    """校验审批结果，并按 checkpoint interrupt ID 构造恢复命令。"""

    pending = _pending_requests(request)
    groups = _decision_groups(decisions, pending)
    resumes = {
        str(item["id"]): {"decisions": _normalize_decisions(item, groups[str(item["id"])])}
        for item in pending
    }
    return Command(resume=resumes)


def build_user_input_resume_command(
    request: Mapping[str, Any],
    answer: Any,
) -> tuple[Command, dict[str, Any]]:
    """校验单个用户问题答案，并按真实 interrupt ID 构造恢复命令。

    答案除 option / options / text 外，还接受 ``{"type": "cancelled"}``：
    用户主动跳过或问题过期后的服务端代答，Agent 收到后自行收尾。
    """

    if request.get("kind") != USER_INPUT_KIND:
        raise ValueError("当前 interrupt 不是用户问题。")
    normalized_question = normalize_user_question_batch(request.get("questions"))
    try:
        normalized_answer = normalize_user_answer_batch(normalized_question, answer)
    except ValueError as exc:
        # 答案不合法要落成 422 并带稳定错误码，不能混在普通 ValueError 的 400 里，
        # 否则前端只能按自然语言文案猜错在哪。
        raise UserInteractionAnswerError(str(exc)) from exc
    interrupt_id = str(request.get("id", ""))
    if not interrupt_id:
        raise ValueError("用户问题缺少 interrupt ID。")
    return Command(resume={interrupt_id: normalized_answer}), normalized_answer
