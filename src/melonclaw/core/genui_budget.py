"""GenUI 单条助手消息卡片额度与单用户消息尝试计数的线程安全预算器。"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

RENDER_UI_TOOL_NAME = "render_ui"
GENUI_TOOL_NAMES = frozenset({RENDER_UI_TOOL_NAME})
GENUI_SPEC_VERSION = 1
# 在 Checkpoint 写入前替换不安全 GenUI 调用参数的受控拒绝标记。
GENUI_REJECTED_MARKER = "__melonclaw_genui_rejected__"

MAX_CARD_BYTES = 96 * 1024
MAX_CARDS_PER_MESSAGE = 3
MAX_TOTAL_CARDS_BYTES = 224 * 1024
MAX_ATTEMPTS_PER_USER_MESSAGE = 5


def compact_json_bytes(value: Any) -> int:
    """按设计契约计算紧凑 UTF-8 JSON 字节数，禁止 NaN/Infinity。"""

    return len(
        json.dumps(
            value,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    )


def rejected_reason_message(code: str) -> str:
    """返回中间件统一使用的预脱敏/超限拒绝错误文本。"""

    if code == "GENUI_PAYLOAD_TOO_LARGE":
        return (
            "GENUI_PAYLOAD_TOO_LARGE: 工具参数超过 128 KiB 安全上限，已拒绝。"
            "请精简数据后重试，或改用 Markdown/文件交付。"
        )
    if code == "GENUI_REDACTED_INPUT":
        return (
            "GENUI_REDACTED_INPUT: 工具参数包含受保护凭据或敏感字段，已拒绝。"
            "请移除敏感内容后重试，或改用普通文字说明。"
        )
    return f"{code}: 工具参数未通过安全校验，已拒绝。请修正后重试或改用 Markdown 交付。"


class GenUIMessageBudget:
    """单条助手消息内的线程安全 GenUI 卡片额度与单用户消息尝试计数。"""

    def __init__(
        self,
        *,
        assistant_message_id: str,
        user_message_id: str = "",
        max_cards: int = MAX_CARDS_PER_MESSAGE,
        max_card_bytes: int = MAX_CARD_BYTES,
        max_total_bytes: int = MAX_TOTAL_CARDS_BYTES,
        max_attempts: int = MAX_ATTEMPTS_PER_USER_MESSAGE,
    ) -> None:
        self.assistant_message_id = assistant_message_id
        self.user_message_id = user_message_id
        self.max_cards = max_cards
        self.max_card_bytes = max_card_bytes
        self.max_total_bytes = max_total_bytes
        self.max_attempts = max_attempts
        self._lock = threading.Lock()
        self._accepted: dict[str, tuple[str, int, str]] = {}
        self._ui_id_to_call_id: dict[str, str] = {}
        self._attempts: dict[str, set[str]] = {}
        self._hydrated_state: dict[tuple[str, bool], int] = {}

    @staticmethod
    def _fingerprint(ui_spec: Mapping[str, Any]) -> str:
        encoded = json.dumps(
            ui_spec,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def hydrate_from_ui_specs(self, ui_specs: Iterable[Mapping[str, Any]] | None) -> None:
        """恢复执行时从已落库的 ui_specs 重建已用卡片额度，不重复扣减。"""

        if not ui_specs:
            return
        with self._lock:
            for index, ui_spec in enumerate(ui_specs):
                if not isinstance(ui_spec, Mapping):
                    continue
                ui_id = str(ui_spec.get("ui_id") or "")
                if not ui_id or ui_id in self._ui_id_to_call_id:
                    continue
                owner_key = str(ui_spec.get("call_id") or f"persisted:{index}:{ui_id}")
                if owner_key in self._accepted:
                    continue
                card_bytes = compact_json_bytes(ui_spec)
                self._accepted[owner_key] = (ui_id, card_bytes, self._fingerprint(ui_spec))
                self._ui_id_to_call_id[ui_id] = owner_key

    def hydrate_attempts_from_messages(
        self,
        messages: Sequence[Any],
        user_message_id: str,
        *,
        include_pending: bool = True,
    ) -> None:
        """恢复执行时按 Checkpoint 中当前业务用户消息之后的根 Agent GenUI 调用重建尝试次数。"""

        if not user_message_id or not messages:
            return
        cache_key = (user_message_id, include_pending)
        msg_count = len(messages)
        with self._lock:
            if self._hydrated_state.get(cache_key) == msg_count:
                return
        start_index = 0
        for idx in range(msg_count - 1, -1, -1):
            msg = messages[idx]
            msg_type = getattr(msg, "type", None)
            msg_id = getattr(msg, "id", None)
            if isinstance(msg, Mapping):
                msg_type = msg.get("role") or msg.get("type")
                msg_id = msg.get("id")
            if msg_type in {"human", "user"} and str(msg_id or "") == user_message_id:
                start_index = idx + 1
                break
        slice_msgs = messages[start_index:]
        answered_ids: set[str] = set()
        if not include_pending:
            for msg in slice_msgs:
                msg_type = getattr(msg, "type", None)
                tc_id = getattr(msg, "tool_call_id", None)
                if isinstance(msg, Mapping):
                    msg_type = msg.get("role") or msg.get("type")
                    tc_id = msg.get("tool_call_id")
                if msg_type == "tool" and tc_id:
                    answered_ids.add(str(tc_id))
        with self._lock:
            seen = self._attempts.setdefault(user_message_id, set())
            for msg in slice_msgs:
                msg_type = getattr(msg, "type", None)
                if isinstance(msg, Mapping):
                    msg_type = msg.get("role") or msg.get("type")
                    tool_calls = msg.get("tool_calls") or ()
                    invalid_calls = msg.get("invalid_tool_calls") or ()
                else:
                    tool_calls = getattr(msg, "tool_calls", None) or ()
                    invalid_calls = getattr(msg, "invalid_tool_calls", None) or ()
                if msg_type not in {"ai", "assistant"}:
                    continue
                for idx_c, tc in enumerate(tool_calls):
                    if not isinstance(tc, Mapping) or tc.get("name") not in GENUI_TOOL_NAMES:
                        continue
                    cid = str(tc.get("id") or f"ckpt:{idx_c}")
                    if include_pending or cid in answered_ids:
                        seen.add(cid)
                for idx_i, inv in enumerate(invalid_calls):
                    if not isinstance(inv, Mapping) or inv.get("name") not in GENUI_TOOL_NAMES:
                        continue
                    cid = str(inv.get("id") or f"ckpt:inv:{idx_i}")
                    if include_pending or cid in answered_ids:
                        seen.add(cid)
            self._hydrated_state[cache_key] = msg_count

    def record_attempt(self, user_message_id: str, tool_call_id: str) -> bool:
        """按 user_message_id 与唯一调用 ID 计次（在参数解析前调用）。超限返回 False。"""

        key = user_message_id or self.user_message_id or self.assistant_message_id
        with self._lock:
            seen = self._attempts.setdefault(key, set())
            if tool_call_id in seen:
                return True
            if len(seen) >= self.max_attempts:
                return False
            seen.add(tool_call_id)
            return True

    def reserve(self, tool_call_id: str, ui_spec: Mapping[str, Any]) -> tuple[bool, str | None]:
        """原子校验并扣减单卡、总卡数与总字节额度；冲突或超额时回滚并拒绝。"""

        ui_id = str(ui_spec.get("ui_id") or "")
        card_bytes = compact_json_bytes(ui_spec)
        content_hash = self._fingerprint(ui_spec)
        with self._lock:
            existing = self._accepted.get(tool_call_id)
            if existing is not None:
                if existing[0] == ui_id and existing[2] == content_hash:
                    return True, None
                return False, "GENUI_ID_CONFLICT"
            owner = self._ui_id_to_call_id.get(ui_id)
            if owner is not None and owner != tool_call_id:
                return False, "GENUI_ID_CONFLICT"
            if card_bytes > self.max_card_bytes:
                return False, "GENUI_PAYLOAD_TOO_LARGE"
            current_total = sum(size for _, size, _ in self._accepted.values())
            if len(self._accepted) + 1 > self.max_cards:
                return False, "GENUI_BUDGET_EXCEEDED"
            if current_total + card_bytes > self.max_total_bytes:
                return False, "GENUI_BUDGET_EXCEEDED"
            self._accepted[tool_call_id] = (ui_id, card_bytes, content_hash)
            self._ui_id_to_call_id[ui_id] = tool_call_id
            return True, None


__all__ = [
    "GENUI_REJECTED_MARKER",
    "GENUI_SPEC_VERSION",
    "GENUI_TOOL_NAMES",
    "MAX_ATTEMPTS_PER_USER_MESSAGE",
    "MAX_CARDS_PER_MESSAGE",
    "MAX_CARD_BYTES",
    "MAX_TOTAL_CARDS_BYTES",
    "RENDER_UI_TOOL_NAME",
    "GenUIMessageBudget",
    "compact_json_bytes",
    "rejected_reason_message",
]
