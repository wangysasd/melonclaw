"""Property, dataset, and form contracts shared by GenUI tool calls and projections."""
from __future__ import annotations

import copy
import math
import re
from collections.abc import Mapping
from decimal import Decimal
from typing import Any
from urllib.parse import unquote, urlsplit
from uuid import UUID

from melonclaw.core.genui_directives import (
    FORBIDDEN_KEYS,
    MAX_ERROR_ISSUES,
    MAX_PUSH_ITEMS,
    GenUIValidationError,
    is_finite_number,
    resolve_json_pointer,
)
from melonclaw.core.tool_redaction import is_secret_field_name

GAPS = ("sm", "md", "lg", "xl")
LAYOUTS = frozenset({"Card", "Grid", "Stack", "Tabs"})
FIELD_BINDINGS = {
    "Select": "value",
    "Radio": "value",
    "Checkbox": "checked",
    "Switch": "checked",
    "Input": "value",
    "Textarea": "value",
    "Slider": "value",
}
INTERACTIVE_CONTROL_TYPES = frozenset({"Button", *FIELD_BINDINGS})
CHECKS = frozenset({"required", "email", "numeric", "minLength", "maxLength", "min", "max"})
AGGREGATIONS = frozenset({"sum", "avg", "count", "min", "max"})

COMPONENT_PROPS: dict[str, dict[str, Any]] = {
    "Card": {"title": str, "description": str, "maxWidth": ("sm", "md", "lg", "full"), "centered": bool},
    "Stack": {
        "direction": ("horizontal", "vertical"),
        "gap": ("none", *GAPS),
        "align": ("start", "center", "end", "stretch"),
        "justify": ("start", "center", "end", "between", "around"),
    },
    "Grid": {"columns": int, "gap": GAPS},
    "Separator": {"orientation": ("horizontal", "vertical")},
    "Tabs": {"tabs": list, "defaultValue": str, "value": str},
    "Heading": {"text": str, "level": ("h1", "h2", "h3", "h4")},
    "Text": {"text": str, "variant": ("body", "caption", "muted", "lead", "code")},
    "Badge": {"text": str, "variant": ("default", "secondary", "destructive", "outline")},
    "Alert": {"title": str, "message": str, "type": ("info", "success", "warning", "error")},
    "Chart": {
        "title": str,
        "chart": ("bar", "line"),
        "x_label": str,
        "unit": str,
        "series": list,
        "rows": list,
        "sources": list,
        "note": str,
        "dataset": dict,
    },
    "DataTable": {"title": str, "columns": list, "rows": list, "dataset": dict},
    "Diff": {"file_name": str, "before": str, "after": str},
    "Button": {"label": str, "variant": ("primary", "secondary", "danger"), "disabled": bool},
    "Link": {"label": str, "href": str},
    "Input": {"label": str, "name": str, "type": ("text", "email", "number"), "placeholder": str, "value": str},
    "Textarea": {"label": str, "name": str, "placeholder": str, "rows": int, "value": str},
    "Select": {
        "label": str,
        "name": str,
        "options": list,
        "option_labels": dict,
        "placeholder": str,
        "value": str,
    },
    "Radio": {"label": str, "name": str, "options": list, "option_labels": dict, "value": str},
    "Checkbox": {"label": str, "name": str, "checked": bool},
    "Switch": {"label": str, "name": str, "checked": bool},
    "Slider": {"label": str, "min": float, "max": float, "step": float, "value": float},
}
for _name in FIELD_BINDINGS.keys() - {"Slider"}:
    COMPONENT_PROPS[_name].update({"checks": list, "validateOn": ("change", "blur", "submit")})

REQUIRED_PROPS: dict[str, set[str]] = {
    "Tabs": {"tabs"},
    "Heading": {"text"},
    "Text": {"text"},
    "Badge": {"text"},
    "Alert": {"title"},
    "Chart": {"title", "chart", "x_label", "unit", "series", "rows", "sources"},
    "DataTable": {"title", "columns", "rows"},
    "Diff": {"file_name", "before", "after"},
    "Button": {"label"},
    "Link": {"label", "href"},
    "Input": {"label", "name"},
    "Textarea": {"label", "name"},
    "Select": {"label", "name", "options"},
    "Radio": {"label", "name", "options"},
    "Checkbox": {"label", "name"},
    "Switch": {"label", "name"},
}

# 允许使用 $state/$item/$format 等指令求值的展示/文案属性（不包含安全路径、结构与配置字段）。
DIRECTIVE_ALLOWED_PROPS: dict[str, frozenset[str]] = {
    "Card": frozenset({"title", "description"}),
    "Heading": frozenset({"text"}),
    "Text": frozenset({"text"}),
    "Badge": frozenset({"text"}),
    "Alert": frozenset({"title", "message"}),
    "Chart": frozenset({"title", "note", "rows"}),
    "DataTable": frozenset({"title", "rows"}),
    "Diff": frozenset({"before", "after"}),
    "Button": frozenset({"label", "disabled"}),
    "Link": frozenset({"label"}),
    "Input": frozenset({"label", "placeholder"}),
    "Textarea": frozenset({"label", "placeholder"}),
    "Select": frozenset({"label", "placeholder"}),
    "Radio": frozenset({"label"}),
    "Checkbox": frozenset({"label"}),
    "Switch": frozenset({"label"}),
    "Slider": frozenset({"label"}),
}

CONTROL_PATH = re.compile(r"^/[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+){0,7}$")
FIELD_NAME = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]{0,31}$")
ACTION_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,31}$")

_UUID_RE = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_KNOWLEDGE_SOURCE_URL_PATTERN = re.compile(
    rf"^/api/knowledge-bases/{_UUID_RE}/documents/{_UUID_RE}/text"
    rf"\?revision_id={_UUID_RE}&offset=[0-9]+&limit=4000$"
)
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SOURCE_ALLOWED_KEYS = frozenset({"id", "title", "url", "quote", "locator", "ref"})


def invalid(path: str, message: str) -> None:
    raise GenUIValidationError("GENUI_VALIDATION_ERROR", message, [(path, message)])


def _strings(value: Any, maximum: int) -> bool:
    return isinstance(value, list) and 0 < len(value) <= maximum and all(
        isinstance(item, str) and 0 < len(item.strip()) <= 120 for item in value
    )


def _safe_link(value: str, *, require_kb_pattern: bool = False) -> bool:
    if not value or len(value) > 2000 or "\\" in value or _CONTROL_CHARS.search(value) or any(ch.isspace() for ch in value):
        return False
    if value.startswith("/api/knowledge-bases/"):
        if require_kb_pattern:
            return bool(_KNOWLEDGE_SOURCE_URL_PATTERN.fullmatch(value))
        return all(part not in {"", ".", ".."} for part in value.split("?", 1)[0][1:].split("/"))
    if not require_kb_pattern and value.startswith(("/outputs/", "/attachments/")):
        return all(part not in {"", ".", ".."} for part in value.split("?", 1)[0][1:].split("/"))
    try:
        parsed = urlsplit(value)
        return bool(parsed.scheme in {"http", "https"} and parsed.hostname and not (parsed.username or parsed.password))
    except ValueError:
        return False


def _validate_asset_ref(ref: Any, path: str, issues: list[tuple[str, str]]) -> None:
    if not isinstance(ref, Mapping):
        issues.append((path, "ref 必须为对象"))
        return
    if set(ref) - {"path", "attachment_id"}:
        issues.append((path, "ref 包含未允许字段"))
        return
    has_path, has_att = "path" in ref, "attachment_id" in ref
    if has_path == has_att:
        issues.append((path, "ref 必须二选一提供 path 或 attachment_id"))
        return
    if has_path:
        raw_path = ref["path"]
        decoded = unquote(raw_path) if isinstance(raw_path, str) else ""
        if (
            not isinstance(raw_path, str)
            or not decoded.startswith("/outputs/")
            or len(decoded) <= len("/outputs/")
            or "\\" in decoded
            or _CONTROL_CHARS.search(decoded)
            or any(ch.isspace() for ch in raw_path)
            or any(part in {"", ".", ".."} or part.startswith(".") for part in decoded[len("/outputs/"):].split("/"))
        ):
            issues.append((f"{path}.path", "仅允许 /outputs/ 下的合法非隐藏相对虚拟成果路径"))
    else:
        raw_att = ref["attachment_id"]
        if not isinstance(raw_att, str):
            issues.append((f"{path}.attachment_id", "必须为合法 UUID"))
        else:
            try:
                UUID(raw_att)
            except (TypeError, ValueError):
                issues.append((f"{path}.attachment_id", "必须为合法 UUID"))


def _validate_chart_props(props: Mapping[str, Any], base_path: str) -> None:
    issues: list[tuple[str, str]] = []

    def _req_str(field: str, max_len: int) -> None:
        val = props.get(field)
        if not isinstance(val, str) or not val.strip():
            issues.append((f"{base_path}.{field}", "必须为非空字符串"))
        elif len(val) > max_len:
            issues.append((f"{base_path}.{field}", f"长度不能超过 {max_len} 字符"))

    _req_str("title", 120)
    _req_str("x_label", 64)
    _req_str("unit", 32)

    if props.get("chart") not in ("bar", "line"):
        issues.append((f"{base_path}.chart", "仅允许 bar 或 line"))

    note = props.get("note")
    if note is not None and (not isinstance(note, str) or len(note) > 500):
        issues.append((f"{base_path}.note", "必须为不超过 500 字符的字符串"))

    series = props.get("series")
    series_count = 0
    if not isinstance(series, list) or not (1 <= len(series) <= 8):
        issues.append((f"{base_path}.series", "必须为长度 1 到 8 的非空字符串数组"))
    else:
        seen_series: set[str] = set()
        for idx, name in enumerate(series):
            if not isinstance(name, str) or not name.strip() or len(name) > 64:
                issues.append((f"{base_path}.series[{idx}]", "系列名称必须为 1–64 字符的非空字符串"))
            elif name in seen_series:
                issues.append((f"{base_path}.series[{idx}]", "系列名称不能重复"))
            else:
                seen_series.add(name)
            if len(issues) >= MAX_ERROR_ISSUES:
                break
        series_count = len(series)

    rows = props.get("rows")
    if not isinstance(rows, list) or not (1 <= len(rows) <= 200):
        issues.append((f"{base_path}.rows", "必须为长度 1 到 200 的数据行数组"))
    else:
        for row_idx, row in enumerate(rows):
            if len(issues) >= MAX_ERROR_ISSUES:
                break
            row_path = f"{base_path}.rows[{row_idx}]"
            if not isinstance(row, list):
                issues.append((row_path, "每行必须为数组"))
                continue
            if series_count and len(row) != series_count + 1:
                issues.append((row_path, f"每行必须包含 1 个横轴标签与 {series_count} 个系列数值"))
                continue
            if not row or not isinstance(row[0], str) or not row[0].strip() or len(row[0]) > 120:
                issues.append((f"{row_path}[0]", "第一列必须为非空字符串标签"))
            for col_idx in range(1, len(row)):
                cell = row[col_idx]
                if cell is not None and not is_finite_number(cell):
                    issues.append(
                        (f"{row_path}[{col_idx}]", "数值列仅允许有限数字或 null，禁止字符串数字与布尔值")
                    )
                    if len(issues) >= MAX_ERROR_ISSUES:
                        break

    sources = props.get("sources")
    if not isinstance(sources, list) or not (1 <= len(sources) <= 30):
        issues.append((f"{base_path}.sources", "必须提供 1 到 30 条来源"))
    else:
        seen_source_ids: set[str] = set()
        for idx, source in enumerate(sources):
            if len(issues) >= MAX_ERROR_ISSUES:
                break
            src_path = f"{base_path}.sources[{idx}]"
            if not isinstance(source, Mapping):
                issues.append((src_path, "来源项必须为对象"))
                continue
            if set(source) - _SOURCE_ALLOWED_KEYS:
                issues.append((src_path, "来源项包含未允许字段"))
            sid = source.get("id")
            if not isinstance(sid, str) or not sid.strip() or len(sid) > 64:
                issues.append((f"{src_path}.id", "必须为 1–64 字符的非空字符串"))
            elif sid in seen_source_ids:
                issues.append((f"{src_path}.id", "来源 id 不能重复"))
            else:
                seen_source_ids.add(sid)
            stitle = source.get("title")
            if not isinstance(stitle, str) or not stitle.strip() or len(stitle) > 200:
                issues.append((f"{src_path}.title", "必须为 1–200 字符的非空字符串"))
            for opt_key, limit in (("locator", 200), ("quote", 1000)):
                opt_val = source.get(opt_key)
                if opt_val is not None and (not isinstance(opt_val, str) or len(opt_val) > limit):
                    issues.append((f"{src_path}.{opt_key}", f"必须为不超过 {limit} 字符的字符串"))
            url = source.get("url")
            if url is not None and (not isinstance(url, str) or not _safe_link(url, require_kb_pattern=True)):
                issues.append((f"{src_path}.url", "仅允许公网 http(s) URL 或已验证同源知识库路径"))
            if "ref" in source and source["ref"] is not None:
                _validate_asset_ref(source["ref"], f"{src_path}.ref", issues)

    if issues:
        raise GenUIValidationError("GENUI_VALIDATION_ERROR", "Chart 组件属性校验失败", issues)


def _expected_type_hint(expected: Any) -> str:
    if isinstance(expected, tuple):
        return f"仅允许：{'/'.join(expected)}"
    if expected is float:
        return "必须为有限数字"
    if expected is bool:
        return "必须为布尔值"
    if expected is int:
        return "必须为整数"
    if expected is str:
        return "必须为字符串"
    if expected is list:
        return "必须为数组"
    if expected is dict:
        return "必须为对象"
    return "属性类型或取值无效"


def validate_component(kind: str, props: Mapping[str, Any], children: list[str], path: str) -> None:
    schema = COMPONENT_PROPS[kind]
    if props.keys() - schema.keys():
        allowed = ", ".join(sorted(schema))
        invalid(path, f"{kind} 包含未允许的属性，仅允许：{allowed}")
    missing = sorted(key for key in REQUIRED_PROPS.get(kind, ()) if props.get(key) is None)
    if missing:
        invalid(path, f"{kind} 缺少必填属性：{', '.join(missing)}")
    for key, value in props.items():
        expected = schema[key]
        if value is None:
            continue
        if isinstance(expected, tuple):
            valid = value in expected
        elif expected is float:
            valid = is_finite_number(value)
        else:
            valid = type(value) is expected
        if not valid:
            if kind in {"Radio", "Select"} and key == "value":
                invalid(f"{path}.{key}", "必须为字符串，保留字符串选项及初值，计算时使用 $lookup 或 $toNumber")
            invalid(f"{path}.{key}", _expected_type_hint(expected))
    if children and kind not in LAYOUTS:
        invalid(path, f"{kind} 不能包含子节点")
    if kind == "Chart":
        _validate_chart_props(props, path)
        return
    if kind == "Grid" and props.get("columns") is not None and not 1 <= props["columns"] <= 6:
        invalid(f"{path}.columns", "网格列数必须为 1–6")
    if kind == "Slider":
        minimum = 0 if props.get("min") is None else props["min"]
        maximum = 100 if props.get("max") is None else props["max"]
        step = 1 if props.get("step") is None else props["step"]
        if not (0 < step and minimum <= maximum):
            invalid(path, "Slider 的 min/max/step 无效，须满足 min <= max 且 step > 0")
    if kind == "Tabs":
        tabs = props["tabs"]
        if not tabs or len(tabs) != len(children) or any(
            not isinstance(tab, dict) or set(tab) != {"label", "value"}
            or not all(isinstance(text, str) and text.strip() for text in tab.values())
            for tab in tabs
        ):
            invalid(f"{path}.tabs", "页签与子面板须一一对应")
        values = {tab["value"] for tab in tabs}
        if len(values) != len(tabs) or any(props.get(key) not in values | {None} for key in ("defaultValue", "value")):
            invalid(f"{path}.tabs", "页签值须唯一且初始页签必须存在")
    if kind == "DataTable":
        columns, rows = props["columns"], props["rows"]
        if not _strings(columns, 30) or len(rows) > 1000 or any(
            not isinstance(row, list) or len(row) != len(columns)
            or any(value is not None and not isinstance(value, (str, bool)) and not is_finite_number(value) for value in row)
            for row in rows
        ):
            invalid(f"{path}.rows", "表格行列或单元格无效")
    if kind == "Diff" and (not props["file_name"].strip() or len(props["before"]) + len(props["after"]) > 60_000):
        invalid(path, "差异文件名或正文长度无效")
    if kind == "Link" and not _safe_link(props["href"]):
        invalid(f"{path}.href", "链接地址不受支持")
    if kind in {"Select", "Radio"}:
        options = props["options"]
        if not _strings(options, 100) or len(set(options)) != len(options):
            invalid(f"{path}.options", 'options 必须是非空且唯一的字符串数组（例如 ["选项A", "选项B"]），不要传对象')
        labels = props.get("option_labels") or {}
        if set(labels) - set(options) or any(not isinstance(label, str) or not 0 < len(label.strip()) <= 120 for label in labels.values()):
            invalid(f"{path}.option_labels", "选项显示名无效")
    for check in props.get("checks") or ():
        if not isinstance(check, dict) or set(check) - {"type", "message", "args"} or (
            not isinstance(check.get("type"), str) or check.get("type") not in CHECKS
            or not isinstance(check.get("message"), str)
            or not isinstance(check.get("args", {}), dict)
        ):
            invalid(
                f"{path}.checks",
                'checks 每项须为 {"type": 规则, "message": "提示", "args"?: {...}}，'
                "type 仅允许 required/email/numeric/minLength/maxLength/min/max",
            )


def field_value(node: Mapping[str, Any], value: Any, path: str) -> None:
    kind, props = node["type"], node["props"]
    if kind in {"Select", "Radio"}:
        if not isinstance(value, str) or value not in props["options"]:
            invalid(path, "值必须是已声明的选项")
    elif kind in {"Checkbox", "Switch"}:
        if type(value) is not bool:
            invalid(path, "值必须是布尔值")
    elif kind == "Slider":
        minimum = 0 if props.get("min") is None else props["min"]
        maximum = 100 if props.get("max") is None else props["max"]
        step = 1 if props.get("step") is None else props["step"]
        if not all(is_finite_number(item) for item in (value, minimum, maximum, step)) or not (
            0 < step and minimum <= value <= maximum
        ):
            invalid(path, "Slider 数值范围无效，须满足 min <= value <= max 且 step > 0")
        ratio = (value - minimum) / step
        if not is_finite_number(ratio) or abs(ratio - round(ratio)) > 1e-8:
            invalid(path, "Slider 数值不符合步长")
    elif not isinstance(value, str) or len(value) > 500 or any(ord(ch) < 32 and ch not in "\n\t" for ch in value):
        invalid(path, "值必须是最多 500 字符的文本")
    for check in props.get("checks") or ():
        rule, args = check["type"], check.get("args", {})
        if rule == "required" and (value is None or isinstance(value, str) and not value.strip()):
            invalid(path, "字段不能为空")
        if rule == "email" and (not isinstance(value, str) or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value)):
            invalid(path, "电子邮箱格式无效")
        if rule == "numeric":
            try:
                if isinstance(value, bool) or not is_finite_number(float(value)):
                    invalid(path, "字段需要数字")
            except (ValueError, TypeError, OverflowError):
                invalid(path, "字段需要数字")
        if rule in {"minLength", "maxLength", "min", "max"}:
            key = {"minLength": "min", "maxLength": "max", "min": "min", "max": "max"}[rule]
            limit = args.get(key)
            actual = len(value) if rule.endswith("Length") and isinstance(value, str) else value
            if not is_finite_number(limit) or not is_finite_number(actual) or (
                actual < limit if key == "min" else actual > limit
            ):
                invalid(path, "字段超出约束范围")


def bound_path(node: Mapping[str, Any]) -> str | None:
    binding = node["props"].get(FIELD_BINDINGS.get(node["type"], ""))
    if isinstance(binding, dict) and set(binding) == {"$bindState"} and isinstance(binding["$bindState"], str):
        if CONTROL_PATH.fullmatch(binding["$bindState"]):
            return binding["$bindState"]
    return None


def _validate_records_and_filters(
    dataset: Any,
    elements: Mapping[str, Any],
    state: Mapping[str, Any],
    path: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    records = dataset.get("records")
    if not isinstance(records, list) or not (1 <= len(records) <= 200):
        invalid(f"{path}.records", "dataset.records 必须包含 1–200 条扁平记录")
    for idx, rec in enumerate(records):
        if not isinstance(rec, dict) or not (1 <= len(rec) <= 30):
            invalid(f"{path}.records[{idx}]", "每条记录必须是包含 1–30 个字段的对象")
        for key, val in rec.items():
            if not isinstance(key, str) or not key.strip() or len(key) > 64 or key in FORBIDDEN_KEYS:
                invalid(f"{path}.records[{idx}]", "记录字段名无效")
            if val is not None and not isinstance(val, (str, bool)) and not is_finite_number(val):
                invalid(f"{path}.records[{idx}].{key}", "记录字段值必须是 JSON 标量或有限数字")

    filters = dataset.get("filters")
    if not isinstance(filters, list) or not (1 <= len(filters) <= 6):
        invalid(f"{path}.filters", "dataset.filters 必须包含 1–6 条筛选绑定")
    choices: dict[str, set[str]] = {}
    for node in elements.values():
        if node.get("type") in {"Select", "Radio"} and (bp := bound_path(node)) is not None:
            raw_opts = node["props"].get("options") or ()
            if isinstance(raw_opts, list) and all(isinstance(opt, str) for opt in raw_opts):
                choices[bp] = set(raw_opts)
    record_keys = {key for rec in records for key in rec}
    seen_paths: set[str] = set()
    for idx, flt in enumerate(filters):
        fpath = f"{path}.filters[{idx}]"
        if not isinstance(flt, dict) or not ({"field", "state_path"} <= flt.keys() <= {"field", "state_path", "all_value"}):
            invalid(fpath, "筛选项须包含 field、state_path，可选 all_value")
        field = flt["field"]
        state_path = flt["state_path"]
        all_value = flt.get("all_value", "all")
        if not isinstance(field, str) or not field.strip() or len(field) > 64:
            invalid(f"{fpath}.field", "筛选字段名无效")
        if field not in record_keys:
            invalid(f"{fpath}.field", f"筛选字段 {field} 在 records 中不存在")
        if not isinstance(state_path, str) or state_path not in choices:
            invalid(f"{fpath}.state_path", "state_path 必须绑定同卡内的 Select 或 Radio 控件")
        if state_path in seen_paths:
            invalid(f"{fpath}.state_path", "同一 dataset 不能重复绑定相同的 state_path")
        seen_paths.add(state_path)
        if not isinstance(all_value, str) or not all_value.strip() or len(all_value) > 64:
            invalid(f"{fpath}.all_value", "all_value 必须为非空字符串")
        initial = resolve_json_pointer(state, state_path, f"{fpath}.state_path")
        if initial is not None and (not isinstance(initial, str) or initial not in choices[state_path]):
            invalid(f"{fpath}.state_path", "初始筛选状态必须在对应控件 options 范围内")
    return records, filters


def _scalar_filter_str(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, float):
        # 与 JS String(number) 的十进制/科学计数法分界一致。
        if val == 0:
            return "0"
        if 1e-6 <= abs(val) < 1e21:
            return format(Decimal(str(val)), "f").removesuffix(".0")
        return str(val).replace("e-0", "e-")
    return str(val)


def _round_half_up(value: float, digits: int) -> float:
    factor = 10**digits
    scaled = value * factor
    if not math.isfinite(scaled):
        invalid("Chart.props.dataset", "聚合结果超出安全数值范围")
    rounded = math.floor(scaled + 0.5) / factor
    return 0.0 if rounded == 0 else rounded


def _cells_equal(expected: Any, actual: Any) -> bool:
    if expected is None or actual is None:
        return expected is actual
    if isinstance(expected, bool) or isinstance(actual, bool):
        return type(expected) is bool and type(actual) is bool and expected == actual
    if is_finite_number(expected) and is_finite_number(actual):
        return float(expected) == float(actual)
    return type(expected) is type(actual) and expected == actual


def filter_dataset_records(
    records: list[Mapping[str, Any]],
    filters: list[Mapping[str, Any]],
    state: Mapping[str, Any],
) -> list[Mapping[str, Any]]:
    active: list[tuple[str, str]] = []
    for flt in filters:
        all_value = flt.get("all_value", "all")
        val = resolve_json_pointer(state, flt["state_path"], flt["state_path"])
        if val is not None and val != all_value:
            active.append((flt["field"], _scalar_filter_str(val)))
    if not active:
        return list(records)
    return [
        rec
        for rec in records
        if all(
            rec.get(field) is not None and _scalar_filter_str(rec.get(field)) == target
            for field, target in active
        )
    ]


def compute_chart_rows(dataset: Mapping[str, Any], state: Mapping[str, Any]) -> list[list[Any]]:
    filtered = filter_dataset_records(dataset["records"], dataset["filters"], state)
    group_by = dataset["group_by"]
    buckets: dict[str, list[Mapping[str, Any]]] = {}
    for rec in filtered:
        raw_group = rec.get(group_by)
        if not isinstance(raw_group, str) or not raw_group.strip() or len(raw_group) > 120:
            invalid("Chart.props.dataset.records", f"分组字段 {group_by} 必须为非空字符串")
        buckets.setdefault(raw_group, []).append(rec)

    ordered_groups: list[str] = []
    seen: set[str] = set()
    for name in dataset.get("group_order") or ():
        if name in buckets and name not in seen:
            ordered_groups.append(name)
            seen.add(name)
    for name in sorted(buckets):
        if name not in seen:
            ordered_groups.append(name)

    rows: list[list[Any]] = []
    for group in ordered_groups:
        group_recs = buckets[group]
        row: list[Any] = [group]
        for metric in dataset["metrics"]:
            agg, field = metric["agg"], metric["field"]
            if agg == "count":
                val: Any = sum(1 for r in group_recs if field == "*" or r.get(field) is not None)
            else:
                nums = [r.get(field) for r in group_recs if is_finite_number(r.get(field))]
                if not nums:
                    val = None
                elif agg == "sum":
                    total = sum(nums)
                    if not is_finite_number(total):
                        invalid("Chart.props.dataset", "聚合结果超出安全数值范围")
                    val = total if all(type(n) is int for n in nums) else _round_half_up(float(total), 6)
                elif agg == "avg":
                    val = _round_half_up(sum(float(n) for n in nums) / len(nums), 4)
                elif agg == "min":
                    val = min(nums)
                else:
                    val = max(nums)
                if val is not None and not is_finite_number(val):
                    invalid("Chart.props.dataset", "聚合结果超出安全数值范围")
            row.append(val)
        rows.append(row)
    return rows


def _rows_match(expected: list[list[Any]], actual: list[list[Any]]) -> bool:
    if len(expected) != len(actual):
        return False
    for exp_row, act_row in zip(expected, actual):
        if len(exp_row) != len(act_row) or exp_row[0] != act_row[0]:
            return False
        for exp_val, act_val in zip(exp_row[1:], act_row[1:]):
            if exp_val is None or act_val is None:
                if exp_val is not act_val:
                    return False
            elif is_finite_number(exp_val) and is_finite_number(act_val):
                if abs(float(exp_val) - float(act_val)) > 1e-4:
                    return False
            elif not _cells_equal(exp_val, act_val):
                return False
    return True


def validate_chart_dataset(
    dataset: Any,
    props: Mapping[str, Any],
    elements: Mapping[str, Any],
    state: Mapping[str, Any],
    path: str = "Chart.props.dataset",
) -> None:
    if not isinstance(dataset, dict):
        invalid(path, "Chart.props.dataset 必须为对象")
    required = {"records", "filters", "group_by", "metrics"}
    allowed = required | {"group_order"}
    if not (required <= dataset.keys() <= allowed):
        invalid(path, "Chart.props.dataset 须包含 records、filters、group_by、metrics，可选 group_order")
    records, _ = _validate_records_and_filters(dataset, elements, state, path)
    record_keys = {key for rec in records for key in rec}
    group_by = dataset["group_by"]
    if not isinstance(group_by, str) or not group_by.strip() or len(group_by) > 64:
        invalid(f"{path}.group_by", "group_by 必须为非空字段名")
    for idx_r, rec in enumerate(records):
        raw_group = rec.get(group_by)
        if not isinstance(raw_group, str) or not raw_group.strip() or len(raw_group) > 120:
            invalid(f"{path}.records[{idx_r}].{group_by}", f"分组字段 {group_by} 必须为非空字符串")
    group_order = dataset.get("group_order")
    if group_order is not None:
        if not _strings(group_order, 200) or len(set(group_order)) != len(group_order):
            invalid(f"{path}.group_order", "group_order 必须为唯一且非空的字符串数组")
    metrics = dataset["metrics"]
    if not isinstance(metrics, list) or len(metrics) != len(props["series"]):
        invalid(f"{path}.metrics", "metrics 数量必须与 Chart.props.series 一致")
    for idx, metric in enumerate(metrics):
        mpath = f"{path}.metrics[{idx}]"
        if not isinstance(metric, dict) or metric.keys() != {"field", "series", "agg"}:
            invalid(mpath, "每个 metric 须且仅包含 field、series、agg")
        if not isinstance(metric["agg"], str) or metric["agg"] not in AGGREGATIONS:
            invalid(f"{mpath}.agg", "agg 仅允许 sum/avg/count/min/max")
        if not isinstance(metric["field"], str) or not metric["field"].strip() or len(metric["field"]) > 64:
            invalid(f"{mpath}.field", "field 必须为非空字符串")
        if not (metric["agg"] == "count" and metric["field"] == "*") and metric["field"] not in record_keys:
            invalid(f"{mpath}.field", f"指标字段 {metric['field']} 在 records 中不存在")
        if metric["series"] != props["series"][idx]:
            invalid(f"{mpath}.series", "metrics[i].series 必须与 Chart.props.series[i] 一致")
    expected_rows = compute_chart_rows(dataset, state)
    if not _rows_match(expected_rows, props["rows"]):
        invalid(path, "Chart.props.rows 与初始状态按 dataset 聚合的结果不一致")


def compute_table_rows(dataset: Mapping[str, Any], state: Mapping[str, Any]) -> list[list[Any]]:
    filtered = filter_dataset_records(dataset["records"], dataset["filters"], state)
    column_fields = dataset["column_fields"]
    return [[rec.get(col) for col in column_fields] for rec in filtered]


def validate_table_dataset(
    dataset: Any,
    props: Mapping[str, Any],
    elements: Mapping[str, Any],
    state: Mapping[str, Any],
    path: str = "DataTable.props.dataset",
) -> None:
    if not isinstance(dataset, dict) or dataset.keys() != {"records", "filters", "column_fields"}:
        invalid(path, "DataTable.props.dataset 须且仅包含 records、filters、column_fields")
    records, _ = _validate_records_and_filters(dataset, elements, state, path)
    record_keys = {key for rec in records for key in rec}
    column_fields = dataset["column_fields"]
    if not isinstance(column_fields, list) or len(column_fields) != len(props["columns"]) or any(
        not isinstance(col, str) or not col.strip() or len(col) > 64 or col not in record_keys
        for col in column_fields
    ):
        invalid(f"{path}.column_fields", "column_fields 长度必须与 columns 一致且为 records 中存在的非空字段名")
    expected_rows = compute_table_rows(dataset, state)
    actual_rows = props["rows"]
    if len(expected_rows) != len(actual_rows) or any(
        len(exp_r) != len(act_r) or any(not _cells_equal(e, a) for e, a in zip(exp_r, act_r))
        for exp_r, act_r in zip(expected_rows, actual_rows)
    ):
        invalid(path, "DataTable.props.rows 与初始状态按 dataset 筛选投影的结果不一致")


def validate_submit(
    submit: Any,
    elements: Mapping[str, Any],
    state: Mapping[str, Any],
    *,
    repeat_elements: set[str] | frozenset[str] = frozenset(),
) -> dict[str, Any] | None:
    presses = [key for key, node in elements.items() if node.get("on") == {"press": {"action": "submit_action"}}]
    if not presses and submit is None:
        return None
    if submit is None:
        invalid("submit", '声明了 submit_action 按钮时，必须在顶层提供 submit（包含 action_id、button_id、fields）')
    if not isinstance(submit, dict):
        invalid("submit", "submit 必须为对象，包含 action_id、button_id、fields，可选 label")
    required_keys = {"action_id", "button_id", "fields"}
    allowed_keys = required_keys | {"label"}
    if not (required_keys <= submit.keys() <= allowed_keys):
        invalid("submit", "submit 须包含 action_id、button_id、fields，可选 label")
    action_id = submit["action_id"]
    if not isinstance(action_id, str) or not ACTION_ID_PATTERN.fullmatch(action_id) or action_id == "submit_action" or is_secret_field_name(action_id):
        invalid("submit.action_id", "submit.action_id 须为安全且 1–32 位小写字母开头标识符")
    if len(presses) == 0:
        invalid("submit.button_id", '未找到绑定 on.press={"action":"submit_action"} 的 Button 节点')
    if len(presses) > 1:
        invalid("submit.button_id", "同一张卡只能有一个绑定 submit_action 的 Button 节点")
    if presses != [submit["button_id"]]:
        invalid("submit.button_id", "submit.button_id 必须等于绑定 submit_action 的 Button 元素 ID")
    button_id = submit["button_id"]
    if button_id in repeat_elements:
        invalid("submit.button_id", "提交按钮不能位于 repeat 作用域内")

    raw_label = submit.get("label")
    if raw_label is not None:
        if not isinstance(raw_label, str) or not raw_label.strip() or len(raw_label.strip()) > 40:
            invalid("submit.label", "submit.label 必须为 1–40 字符的非空字符串")
        label = raw_label.strip()
    else:
        raw_btn_label = elements[button_id]["props"].get("label")
        if not isinstance(raw_btn_label, str) or not raw_btn_label.strip() or len(raw_btn_label.strip()) > 40:
            invalid("submit.label", "按钮文案为动态表达式或无效时，必须在 submit.label 提供 1–40 字符静态文本")
        label = raw_btn_label.strip()

    fields = submit["fields"]
    if not isinstance(fields, dict) or not 1 <= len(fields) <= 12:
        invalid("submit.fields", "须声明 1–12 个字段")
    paths: set[str] = set()
    for name, element_id in fields.items():
        if not isinstance(name, str) or not FIELD_NAME.fullmatch(name):
            invalid("submit.fields", "提交字段名须为 1–32 位 ASCII 字母/数字/下划线且以字母开头")
        if is_secret_field_name(name):
            invalid(f"submit.fields.{name}", "禁止声明疑似凭据字段名")
        if not isinstance(element_id, str) or element_id not in elements:
            invalid(f"submit.fields.{name}", "引用的控件元素 ID 不在 elements 中")
        if element_id in repeat_elements:
            invalid(f"submit.fields.{name}", "提交控件不能位于 repeat 作用域内")
        node = elements[element_id]
        if node["type"] not in FIELD_BINDINGS:
            invalid(f"submit.fields.{name}", "submit.fields 只能引用可输入控件（Select/Radio/Checkbox/Switch/Input/Textarea/Slider）")
        path = bound_path(node)
        if path is None:
            invalid(f"submit.fields.{name}", "对应控件须在 props.value 或 props.checked 使用 $bindState")
        if path in paths:
            invalid(f"submit.fields.{name}", "对应控件须绑定独立的状态路径")
        paths.add(path)
        value = resolve_json_pointer(state, path, "state")
        if value is None:
            invalid(f"submit.fields.{name}", "state 中缺少该控件 $bindState 路径对应的初始值")
        if node["type"] not in {"Input", "Textarea"} or value != "":
            field_value(node, value, f"submit.fields.{name}")

    return {
        "action_id": action_id,
        "button_id": button_id,
        "label": label,
        "fields": copy.deepcopy(dict(fields)),
    }


def validate_local_event(events: Any, state: Mapping[str, Any], path: str) -> None:
    """Allow bounded card-local button actions and the one submitted action."""
    if not isinstance(events, dict) or events.keys() != {"press"} or not isinstance(events["press"], dict):
        invalid(path, "按钮只能声明一个按下动作")
    binding = events["press"]
    action, params = binding.get("action"), binding.get("params")
    if action in ("submit_action", "validateForm"):
        if binding.keys() != {"action"}:
            invalid(path, "该动作不能带自定义参数")
        return
    if action not in ("setState", "pushState", "removeState") or binding.keys() != {"action", "params"}:
        invalid(path, "不支持该卡片动作")
    key = "index" if action == "removeState" else "value"
    if not isinstance(params, dict) or params.keys() != {"statePath", key}:
        invalid(path, "本地动作参数无效")
    pointer = params["statePath"]
    if not isinstance(pointer, str) or not re.fullmatch(r"/local/[a-zA-Z0-9_-]{1,40}", pointer):
        invalid(path, "本地动作只写已声明的 /local/ 路径")
    current = resolve_json_pointer(state, pointer, path)
    value = params[key]
    if action == "removeState":
        valid = type(value) is int and value >= 0 and isinstance(current, list)
    elif action == "pushState":
        valid = isinstance(current, list) and len(current) < MAX_PUSH_ITEMS and _local_scalar(value)
    else:
        valid = _local_scalar(current) and type(value) is type(current) and _local_scalar(value)
    if not valid:
        invalid(path, "本地动作值与已声明的状态不匹配")


def _local_scalar(value: Any) -> bool:
    return isinstance(value, bool) or is_finite_number(value) or (isinstance(value, str) and len(value) <= 500)
