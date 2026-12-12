"""Validation and chat input for a submitted GenUI card."""
from __future__ import annotations

import hashlib
import json
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr

from melonclaw.core.genui_budget import compact_json_bytes
from melonclaw.core.genui_catalog import GenUIValidationError, validate_ui_spec_envelope
from melonclaw.core.genui_components import field_value
from melonclaw.core.genui_guard import contains_secret_or_unsafe_genui_args
from melonclaw.core.genui_text import GENUI_ACTION_INPUT_HEADER, GENUI_ACTION_SUMMARY_PREFIX
from melonclaw.repository import ConversationBusyError, ConversationNotFoundError
from melonclaw.services.errors import AgentExecutionError


class UIActionSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    source_assistant_message_id: UUID
    ui_id: str = Field(pattern=r"^ui_[a-f0-9]{8}$")
    action_id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")
    payload: dict[str, StrictStr | StrictBool | StrictInt | StrictFloat] = Field(min_length=1, max_length=12)

    def reference(self) -> dict[str, str]:
        return {
            "source_assistant_message_id": str(self.source_assistant_message_id),
            "ui_id": self.ui_id,
            "action_id": self.action_id,
        }

    def fingerprint(self, model_id, skill_id, knowledge_ids, capabilities) -> str:
        data = [self.model_dump(mode="json"), model_id, skill_id, knowledge_ids, capabilities]
        encoded = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(encoded.encode()).hexdigest()

    def agent_input(self, *, action_label: str | None = None) -> str:
        body: dict[str, object] = {"action_id": self.action_id, "payload": self.payload}
        if action_label:
            body["label"] = action_label
        data = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return f"{GENUI_ACTION_INPUT_HEADER}\n{data}"


async def resolve_ui_action(storage, conversation_id, user_id, action: UIActionSubmission) -> tuple[str, str]:
    source = await storage.get_visible_message(conversation_id, user_id, action.source_assistant_message_id)
    if not source or source["role"] != "assistant":
        raise ConversationNotFoundError
    if source["status"] != "completed":
        raise ConversationBusyError("交互卡所属回复尚未完成。")
    latest = await storage.get_latest_assistant(conversation_id, user_id, completed_only=True)
    if not latest or str(latest["id"]) != str(action.source_assistant_message_id):
        raise ConversationBusyError("该交互卡已过期，请使用最新回复。")
    cards = source.get("ui_specs") or ()
    saved = next((card for card in cards if isinstance(card, dict) and card.get("ui_id") == action.ui_id), None)
    envelope = validate_ui_spec_envelope(saved)
    if not envelope or envelope["mode"] != "interactive" or "submit" not in envelope:
        raise ConversationNotFoundError
    submit = envelope["submit"]
    fields, nodes = submit["fields"], envelope["spec"]["elements"]
    if (
        action.action_id != submit["action_id"]
        or action.payload.keys() != fields.keys()
        or compact_json_bytes(action.payload) > 4096
        or contains_secret_or_unsafe_genui_args(action.payload)[0]
    ):
        raise AgentExecutionError("表单字段、动作或数据大小无效。", status_code=422)
    pieces: list[str] = []
    for name, element_id in fields.items():
        node, value = nodes[element_id], action.payload[name]
        try:
            field_value(node, value, f"payload.{name}")
        except GenUIValidationError as exc:
            raise AgentExecutionError(exc.format_message(), status_code=422) from None
        props = node["props"]
        label = " ".join(str(props.get("label") or name).split())[:48]
        if type(value) is bool:
            displayed = "是" if value else "否"
        else:
            displayed = (props.get("option_labels") or {}).get(str(value), str(value))
        pieces.append(f"{label}={' '.join(displayed.split())[:48]}")
    action_label = str(submit.get("label") or "").strip()[:40] or "提交"
    prefix = f"{GENUI_ACTION_SUMMARY_PREFIX}{action_label}」（"
    body = "，".join(pieces)[: max(1, 499 - len(prefix))]
    return f"{prefix}{body}）", action_label


async def validate_ui_action(storage, conversation_id, user_id, action: UIActionSubmission) -> str:
    summary, _ = await resolve_ui_action(storage, conversation_id, user_id, action)
    return summary
