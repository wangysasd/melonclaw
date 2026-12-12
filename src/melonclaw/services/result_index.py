"""从最终回答的 Markdown 语法与 GenUI 卡片提取交付引用，不扫描工作区或执行过程。"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import unquote
from uuid import UUID

from markdown_it import MarkdownIt

from melonclaw.storage.results import result_path_parts

_MARKDOWN = MarkdownIt("commonmark", {"html": False})
_UUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.IGNORECASE)


def asset_ref(value: Any) -> dict[str, str] | None:
    if not isinstance(value, dict) or len(value) != 1:
        return None
    path = value.get("path")
    if isinstance(path, str):
        try:
            result_path_parts(path)
        except ValueError:
            return None
        return {"path": path}
    attachment = value.get("attachment_id")
    if isinstance(attachment, str) and _UUID.fullmatch(attachment):
        return {"attachment_id": str(UUID(attachment))}
    return None


def asset_key(ref: dict[str, str]) -> str:
    return ref["path"] if "path" in ref else f"/attachments/{ref['attachment_id']}"


def _href_ref(href: str) -> dict[str, str] | None:
    href = unquote(href)
    if href.startswith("/attachments/"):
        return asset_ref({"attachment_id": href[len("/attachments/"):]})
    return asset_ref({"path": href})


def extract_ui_spec_refs(ui_specs: Iterable[Mapping[str, Any]] | None) -> list[dict[str, str]]:
    """从 GenUI 卡片的 Chart.sources[].ref 与 Link.props.href 提取交付引用。"""

    refs: dict[str, dict[str, str]] = {}
    for card in ui_specs or ():
        if not isinstance(card, Mapping):
            continue
        spec = card.get("spec")
        elements = spec.get("elements") if isinstance(spec, Mapping) else None
        if not isinstance(elements, Mapping):
            continue
        for node in elements.values():
            if not isinstance(node, Mapping):
                continue
            props = node.get("props")
            if not isinstance(props, Mapping):
                continue
            node_type = node.get("type")
            if node_type == "Link" and isinstance(props.get("href"), str):
                ref = _href_ref(props["href"])
                if ref:
                    refs[asset_key(ref)] = ref
            elif node_type == "Chart" and isinstance(props.get("sources"), list):
                for src in props["sources"]:
                    if isinstance(src, Mapping) and "ref" in src:
                        ref = asset_ref(src["ref"])
                        if ref:
                            refs[asset_key(ref)] = ref
    return list(refs.values())


def extract_result_refs(
    content: str,
    ui_specs: Iterable[Mapping[str, Any]] | None = None,
) -> list[dict[str, str]]:
    refs: dict[str, dict[str, str]] = {}
    for token in _MARKDOWN.parse(content):
        if token.type == "inline":
            for child in token.children or []:
                href = child.attrGet("href") if child.type == "link_open" else (
                    child.attrGet("src") if child.type == "image" else None
                )
                if href:
                    ref = _href_ref(href)
                    if ref:
                        refs[asset_key(ref)] = ref
    for ref in extract_ui_spec_refs(ui_specs):
        refs[asset_key(ref)] = ref
    return list(refs.values())


def message_result_refs(message: dict[str, Any]) -> list[dict[str, str]]:
    if message["role"] != "assistant" or message["status"] != "completed":
        return []
    return extract_result_refs(message["content"], message.get("ui_specs"))
