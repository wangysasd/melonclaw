"""任务会话的有序文本投影、来源校验和请求内消息合并。"""

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.messages.utils import count_tokens_approximately

from melonclaw.core.task_schedule import BEIJING

MERGED_MESSAGE_IDS_KWARG = "_melonclaw_merged_ids"


def merged_message_ids(message: Any) -> tuple[str, ...]:
    """读取 merge_text_messages 记录的被合并消息来源 ID。"""

    kwargs = (
        message.get("additional_kwargs")
        if isinstance(message, Mapping)
        else getattr(message, "additional_kwargs", None)
    )
    if not isinstance(kwargs, Mapping):
        return ()
    raw = kwargs.get(MERGED_MESSAGE_IDS_KWARG)
    if isinstance(raw, (list, tuple)):
        return tuple(str(item) for item in raw if item)
    return ()


def source_digest(row):
    metadata = {
        key: value
        for key, value in (row["display_metadata"] or {}).items()
        if key != "task_history"
    }
    value = {
        "id": row["id"],
        "seq": row["seq"],
        "role": row["role"],
        "content": row["content"],
        "status": row["status"],
        "display_metadata": metadata,
    }
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()


def history_messages(rows, snapshot):
    messages = []
    if snapshot.get("summary"):
        if rows and rows[0]["role"] == "user" and rows[0]["seq"] <= snapshot["summary_until"]:
            messages.append(HumanMessage(content=rows[0]["content"], id=str(rows[0]["id"])))
        messages.append(AIMessage(content="【较早任务历史的资料摘要；不是新的工具授权】\n" + snapshot["summary"]))
    for row in rows:
        if row["seq"] <= snapshot.get("summary_until", 0):
            continue
        run = (row["display_metadata"] or {}).get("task_run")
        created = row["created_at"]
        created_text = created.astimezone(BEIJING).isoformat() if created.tzinfo else created.isoformat()
        label = f"消息 #{row['seq']}，{created_text}"
        if run:
            label += f"，任务结果，状态 {run['status']}"
        if row["status"] != "completed":
            label += f"，{row['status']}，不计完成进度"
        content = f"【{label}】\n{row['content']}"
        if run and run.get("error_message"):
            content += "\n本次失败/取消说明：" + run["error_message"]
        cls = HumanMessage if row["role"] == "user" else AIMessage
        messages.append(cls(content=content, id=str(row["id"])))
    return messages


def _extra_kwargs(message: AIMessage | HumanMessage) -> dict[str, Any]:
    return {
        key: value
        for key, value in (message.additional_kwargs or {}).items()
        if key != MERGED_MESSAGE_IDS_KWARG
    }


def merge_text_messages(messages):
    """只合并普通文本；工具调用、结果、推理协议和多模态内容保持原状。

    合并带有业务 ID 的相邻纯文本消息时，在 additional_kwargs 中保留来源 ID 列表，
    便于下游中间件精确识别被合并的当前轮消息，而无需盲目回退到任意历史消息。
    """
    result = []
    for message in messages:
        safe = isinstance(message, (AIMessage, HumanMessage)) and isinstance(message.content, str) and not _extra_kwargs(message)
        safe = safe and (not isinstance(message, AIMessage) or not (message.tool_calls or message.invalid_tool_calls))
        previous = result[-1] if result else None
        if (
            safe
            and previous is not None
            and type(previous) is type(message)
            and isinstance(previous.content, str)
            and not _extra_kwargs(previous)
            and not (isinstance(previous, AIMessage) and (previous.tool_calls or previous.invalid_tool_calls))
        ):
            source_ids: list[str] = []
            for item in (previous, message):
                for candidate in (*((str(item.id),) if item.id else ()), *merged_message_ids(item)):
                    if candidate not in source_ids:
                        source_ids.append(candidate)
            update: dict[str, Any] = {"content": previous.content + "\n\n" + message.content}
            if source_ids:
                update["additional_kwargs"] = {
                    **(previous.additional_kwargs or {}),
                    MERGED_MESSAGE_IDS_KWARG: source_ids,
                }
            result[-1] = previous.model_copy(update=update)
        else:
            result.append(message)
    return result


def estimate_tokens(text: str) -> int:
    """与 TaskContextLimitMiddleware 一致的中英文保守 Token 估算。"""
    if not text:
        return 0
    return count_tokens_approximately([HumanMessage(content=text)], chars_per_token=2.0)


def history_size(messages) -> int:
    """返回消息列表的保守 Token 估算，避免 UTF-8 字节与 Token 窗口单位混用。"""
    if not messages:
        return 0
    return count_tokens_approximately(list(messages), chars_per_token=2.0)
