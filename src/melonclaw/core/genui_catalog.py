"""GenUI 共享协议、统一结构校验与确定性卡片编号。

本模块是纯基础件，不依赖 agent、tool、output、services 或 repository，
供 tool/genui.py、core/genui_guard.py、middleware/genui_budget.py
与 output/ui_specs.py 共用同一份规则与错误码。
"""

from __future__ import annotations

import copy
import hashlib
import re
from collections.abc import Mapping
from typing import Any

from melonclaw.core.genui_budget import (
    GENUI_REJECTED_MARKER,
    GENUI_SPEC_VERSION,
    GENUI_TOOL_NAMES,
    MAX_ATTEMPTS_PER_USER_MESSAGE,
    MAX_CARD_BYTES,
    MAX_CARDS_PER_MESSAGE,
    MAX_TOTAL_CARDS_BYTES,
    RENDER_UI_TOOL_NAME,
    GenUIMessageBudget,
    compact_json_bytes,
)
from melonclaw.core.genui_components import (
    COMPONENT_PROPS,
    CONTROL_PATH,
    DIRECTIVE_ALLOWED_PROPS,
    FIELD_BINDINGS,
    INTERACTIVE_CONTROL_TYPES,
    REQUIRED_PROPS,
    bound_path,
    field_value,
    invalid,
    validate_chart_dataset,
    validate_component,
    validate_local_event,
    validate_submit,
    validate_table_dataset,
)
from melonclaw.core.genui_directives import (
    ALLOWED_DIRECTIVES,
    FORBIDDEN_KEYS,
    MAX_ARGS_BYTES,
    MAX_CONTAINER_DEPTH,
    MAX_DIRECTIVE_STEPS,
    MAX_ERROR_ISSUES,
    MAX_PUSH_ITEMS,
    GenUIValidationError,
    contains_directive,
    eval_visible,
    resolve_json_pointer,
    resolve_value,
    validate_bounded_json,
)
from melonclaw.core.tool_redaction import is_secret_field_name

MAX_ELEMENTS = 80
MAX_TREE_DEPTH = 8
MAX_RENDERED_NODES = 200
MAX_ASSISTANT_STEPS_BYTES = 512 * 1024

ALLOWED_COMPONENTS = frozenset(COMPONENT_PROPS.keys())

FORBIDDEN_STYLE_OR_RAW_PROPS = frozenset(
    {
        "class",
        "className",
        "style",
        "dangerouslySetInnerHTML",
        "innerHTML",
        "outerHTML",
        "html",
        "script",
        "option",
        "echartsOption",
        "echarts_option",
    }
)

_UI_ID_PATTERN = re.compile(r"^ui_[0-9a-f]{8}$")
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ELEMENT_KEYS = frozenset({"type", "props", "children", "visible", "repeat", "on"})

CHART_DESCRIPTION = (
    "Chart 接受 title、chart(bar|line)、x_label、unit、series、rows、sources，可选 note 与 dataset。\n"
    "rows 每行先写横轴标签，再按 series 顺序填数值；至少提供一个真实来源（合成/测试数据须明确标注）。\n"
    "需要本地零请求筛选时，可在 Chart 或 DataTable 传入 dataset：{records, filters, ...} 绑定同卡 Select/Radio 的 $bindState 路径。\n"
    "禁止传入 HTML、脚本、样式类或原始 ECharts option。"
)

_TOOL_EXAMPLE = """示例（支持纯展示与带本地筛选/提交的交互界面；无需交互时可省略 state、控件与 submit）：
```json
{
  "title": "月度指标概览",
  "root": "overview",
  "state": {"filters": {"category": "all"}},
  "elements": {
    "overview": {"type": "Stack", "props": {"direction": "vertical", "gap": "md"}, "children": ["category_select", "tabs", "submit_btn"]},
    "category_select": {"type": "Select", "props": {"name": "category", "label": "分类",
      "options": ["all", "A类", "B类"], "option_labels": {"all": "全部"}, "value": {"$bindState": "/filters/category"}}},
    "tabs": {"type": "Tabs", "props": {"tabs": [{"value": "chart", "label": "趋势"}, {"value": "detail", "label": "明细"}],
      "defaultValue": "chart"}, "children": ["trend_chart", "detail_table"]},
    "trend_chart": {"type": "Chart", "props": {"title": "月度指标", "chart": "bar", "x_label": "月份", "unit": "件",
      "series": ["完成量"], "rows": [["1月", 30], ["2月", 45]], "sources": [{"id": "sample", "title": "合成样例数据"}],
      "dataset": {"group_by": "month", "group_order": ["1月", "2月"],
        "filters": [{"field": "category", "state_path": "/filters/category"}],
        "metrics": [{"field": "value", "series": "完成量", "agg": "sum"}],
        "records": [{"month": "1月", "category": "A类", "value": 18}, {"month": "1月", "category": "B类", "value": 12},
          {"month": "2月", "category": "A类", "value": 25}, {"month": "2月", "category": "B类", "value": 20}]}}},
    "detail_table": {"type": "DataTable", "props": {"title": "明细数据", "columns": ["月份", "分类", "数值"],
      "rows": [["1月", "A类", 18], ["1月", "B类", 12], ["2月", "A类", 25], ["2月", "B类", 20]],
      "dataset": {"column_fields": ["month", "category", "value"],
        "filters": [{"field": "category", "state_path": "/filters/category"}],
        "records": [{"month": "1月", "category": "A类", "value": 18}, {"month": "1月", "category": "B类", "value": 12},
          {"month": "2月", "category": "A类", "value": 25}, {"month": "2月", "category": "B类", "value": 20}]}}},
    "submit_btn": {"type": "Button", "props": {"label": "深入分析", "variant": "primary"}, "on": {"press": {"action": "submit_action"}}}
  },
  "submit": {"action_id": "deep_analyze", "button_id": "submit_btn", "label": "深入分析", "fields": {"category": "category_select"}}
}
```
"""


def describe_genui_tool() -> str:
    contracts = []
    for kind in sorted(ALLOWED_COMPONENTS - {"Chart"}):
        required = REQUIRED_PROPS.get(kind, set())
        props = ", ".join(
            f"{key}{'' if key in required else '?'}:{'/'.join(rule) if isinstance(rule, tuple) else rule.__name__}"
            for key, rule in COMPONENT_PROPS[kind].items()
        )
        contracts.append(f"{kind}({props})")
    return (
        f"{RENDER_UI_TOOL_NAME} 生成受控可视化界面（支持展示与交互卡片）。须提交完整的 title、root、elements，可选 state、submit。\n"
        "elements 是按元素 ID 索引的平铺对象；先在 elements 定义根节点再填入 root，所有节点须从 root 可达。\n"
        "多区域布局用 Stack/Grid/Tabs 汇集 children；Tabs 的 tabs 每项仅含 value 与 label，children 按同序对应各面板。\n"
        "如需本地交互或表单提交：控件在 props.value/checked 写 {\"$bindState\": \"/路径\"} 并在 state 赋初值；"
        "按钮动作放 elements[按钮ID].on.press（如 {\"action\":\"submit_action\"}），并在顶层提供 submit（action_id、button_id、fields，可选 label）。\n"
        '动态文本示例 Text.props.text={"$concat":["合计 ",{"$math":"multiply","a":{"$state":"/form/count"},"b":100}," 元"]}。'
        'Radio/Select 的 options、value 和绑定初值均用字符串。价格用 $lookup.map 覆盖所有选项，'
        '纯数字字符串可用 {"$toNumber":{"$state":"/price"}}。开关用 $cond（条件同 visible，两支同类型）。'
        '本地计费示例 state={"plan":"basic","count":2,"backup":false}，Text.props.text='
        '{"$concat":["月费 ",{"$math":"multiply","a":{"$state":"/count"},"b":{"$math":"add",'
        '"a":{"$lookup":{"$state":"/plan"},"map":{"basic":100,"pro":200,"enterprise":500}},'
        '"b":{"$cond":{"$state":"/backup","eq":true},"$then":20,"$else":0}}}," 元"]}。'
        '元素级 visible 与 props 同级，例如 {"$state":"/form/enabled","eq":true}；Alert.props 使用 title、message、type。'
        '校验写入控件 props.checks，例如 [{"type":"required","message":"必填"},{"type":"email","message":"邮箱格式错误"}]，'
        'validateOn 可选 change、blur、submit。Slider 无 name。\n'
        "不输出样式、HTML、脚本或凭据。\n"
        + _TOOL_EXAMPLE
        + "\n".join(contracts)
        + "\n"
        + CHART_DESCRIPTION
    )


def derive_ui_id(assistant_message_id: str, tool_call_id: str) -> str:
    """按助手消息 ID 与工具调用 ID 确定性派生 ui_<8 hex>。"""

    seed = f"{assistant_message_id}:{tool_call_id}".encode()
    return f"ui_{hashlib.sha256(seed).hexdigest()[:8]}"


def format_render_ui_receipt(ui_id: str, title: str) -> str:
    """返回成功入账后的简短工具回执，不要求模型回显配置。"""

    clean_title = _CONTROL_CHARS.sub("", title).strip()
    return (
        f"配置已接受（ui_id: {ui_id}，标题：{clean_title}）。\n"
        f"在正文独占一行写 {{{{ui:{ui_id}}}}} 可放在指定段落。"
    )


def _bind_prop_key(el_type: str) -> str | None:
    if el_type == "Tabs":
        return "value"
    return FIELD_BINDINGS.get(el_type)


def _validate_element_static(
    el_id: str,
    el: Mapping[str, Any],
    *,
    resolved_state: Mapping[str, Any],
    elements: Mapping[str, Any],
    in_repeat: bool,
    control_paths: set[str],
    directive_budget: list[int],
) -> None:
    """对所有可达节点（含 visible=false 隐藏节点）执行静态结构、禁用键、绑定与安全字段校验。"""

    el_type = el["type"]
    raw_props = el["props"]
    base_path = f"elements.{el_id}.props"

    if "on" in el:
        if el_type != "Button":
            invalid(f"elements.{el_id}.on", "只允许按钮声明动作")
        validate_local_event(el["on"], resolved_state, f"elements.{el_id}.on")

    if el.get("visible") is not None:
        eval_visible(
            el["visible"], _budget=directive_budget,
            state=resolved_state,
            item={} if in_repeat else None,
            index=0 if in_repeat else None,
            in_repeat=in_repeat,
            path=f"elements.{el_id}.visible",
        )

    repeat_cfg = el.get("repeat")
    if repeat_cfg is not None:
        repeat_path = f"elements.{el_id}.repeat"
        if not isinstance(repeat_cfg, Mapping) or not ({"statePath"} <= set(repeat_cfg) <= {"statePath", "key"}):
            invalid(repeat_path, "repeat 须为包含 statePath（可选 key）的对象")
        if not isinstance(repeat_cfg.get("statePath"), str):
            invalid(f"{repeat_path}.statePath", "repeat.statePath 必须为字符串路径")
        if "key" in repeat_cfg and (not isinstance(repeat_cfg["key"], str) or not repeat_cfg["key"].strip() or len(repeat_cfg["key"]) > 64):
            invalid(f"{repeat_path}.key", "repeat.key 必须为 1–64 字符非空字符串")
        repeat_items = resolve_json_pointer(resolved_state, repeat_cfg["statePath"], f"{repeat_path}.statePath")
        if repeat_items is not None and (not isinstance(repeat_items, list) or len(repeat_items) > 200):
            invalid(f"{repeat_path}.statePath", "repeat 引用的状态必须是最多 200 项的数组")

    for key in raw_props:
        if key in FORBIDDEN_STYLE_OR_RAW_PROPS:
            raise GenUIValidationError(
                "GENUI_VALIDATION_ERROR",
                "禁止模型自带样式类、HTML 或原始图表配置",
                [(f"{base_path}.{key}", "不允许的属性")],
            )

    schema = COMPONENT_PROPS[el_type]
    if raw_props.keys() - schema.keys():
        allowed = ", ".join(sorted(schema))
        invalid(base_path, f"{el_type} 包含未允许的属性，仅允许：{allowed}")

    missing = sorted(key for key in REQUIRED_PROPS.get(el_type, ()) if raw_props.get(key) is None)
    if missing:
        invalid(base_path, f"{el_type} 缺少必填属性：{', '.join(missing)}")

    allowed_directives = DIRECTIVE_ALLOWED_PROPS.get(el_type, frozenset())
    allowed_bind_key = _bind_prop_key(el_type)
    resolved_static_props = dict(raw_props)

    for key, value in raw_props.items():
        prop_path = f"{base_path}.{key}"
        if isinstance(value, Mapping) and "$bindState" in value:
            if key != allowed_bind_key or set(value) != {"$bindState"}:
                invalid(prop_path, "此属性不支持双向绑定")
            pointer = value["$bindState"]
            if not isinstance(pointer, str) or not CONTROL_PATH.fullmatch(pointer) or pointer in control_paths:
                invalid(prop_path, "状态路径必须合法且独立")
            if any(is_secret_field_name(seg) for seg in pointer.lstrip("/").split("/")):
                invalid(prop_path, "状态路径不能包含疑似凭据字段名")
            control_paths.add(pointer)
            resolved_static_props[key] = resolve_json_pointer(resolved_state, pointer, prop_path)
            continue

        if contains_directive(value):
            if key not in allowed_directives:
                invalid(prop_path, f"{el_type}.{key} 不允许使用动态指令")
            # 即使 visible=false，也先校验证明指令语法、指针格式与作用域合法。
            eval_val = resolve_value(
                value, _budget=directive_budget,
                state=resolved_state,
                item={} if in_repeat else None,
                index=0 if in_repeat else None,
                in_repeat=in_repeat,
                path=prop_path,
            )
            if in_repeat and eval_val is None:
                expected_type = schema.get(key)
                if expected_type is str:
                    eval_val = "x"
                elif expected_type is bool:
                    eval_val = False
                elif expected_type is int:
                    eval_val = 0
                elif expected_type is float:
                    eval_val = 0.0
                elif expected_type is list:
                    eval_val = []
            resolved_static_props[key] = eval_val

    chart_dataset = resolved_static_props.pop("dataset", None) if el_type == "Chart" else None
    table_dataset = resolved_static_props.pop("dataset", None) if el_type == "DataTable" else None

    if el_type in FIELD_BINDINGS:
        raw_name = raw_props.get("name")
        if isinstance(raw_name, str) and is_secret_field_name(raw_name):
            invalid(f"{base_path}.name", "控件 name 不能使用疑似凭据字段名")

    validate_component(el_type, resolved_static_props, el.get("children") or [], base_path)

    if el_type in FIELD_BINDINGS and isinstance(raw_props.get(FIELD_BINDINGS[el_type]), Mapping):
        binding_key = FIELD_BINDINGS[el_type]
        initial = resolved_static_props.get(binding_key)
        if initial is not None and (initial != "" or el_type not in {"Input", "Textarea"}):
            field_value(el, initial, f"{base_path}.{binding_key}")

    if chart_dataset is not None:
        validate_chart_dataset(chart_dataset, resolved_static_props, elements, resolved_state, f"{base_path}.dataset")
    if table_dataset is not None:
        validate_table_dataset(table_dataset, resolved_static_props, elements, resolved_state, f"{base_path}.dataset")


def validate_ui_spec(raw_args: Mapping[str, Any]) -> dict[str, Any]:
    """统一校验 render_ui 参数，返回规范化后的 {title, mode, spec, submit?}。"""

    if not isinstance(raw_args, Mapping):
        raise GenUIValidationError("GENUI_VALIDATION_ERROR", "参数必须为 JSON 对象", [("args", "必须为对象")])

    validate_bounded_json(dict(raw_args), max_bytes=MAX_ARGS_BYTES, max_depth=MAX_CONTAINER_DEPTH)

    extra_top = set(raw_args) - {"title", "root", "elements", "state", "submit"}
    if extra_top:
        raise GenUIValidationError(
            "GENUI_VALIDATION_ERROR",
            "顶层包含未允许字段",
            [(key, "顶层仅允许 title/root/elements/state/submit") for key in sorted(extra_top)],
        )

    title = raw_args.get("title")
    if not isinstance(title, str) or not title.strip() or len(title) > 120:
        raise GenUIValidationError("GENUI_VALIDATION_ERROR", "title 无效", [("title", "必须为 1–120 字符的非空字符串")])
    clean_title = _CONTROL_CHARS.sub("", title).strip()
    if not clean_title:
        raise GenUIValidationError("GENUI_VALIDATION_ERROR", "title 无效", [("title", "必须包含有效可见字符")])

    root = raw_args.get("root")
    if not isinstance(root, str) or not root.strip() or len(root) > 64 or root in FORBIDDEN_KEYS:
        raise GenUIValidationError("GENUI_VALIDATION_ERROR", "root 无效", [("root", "必须为 1–64 字符的合法元素 ID")])

    elements = raw_args.get("elements")
    if not isinstance(elements, Mapping) or not (1 <= len(elements) <= MAX_ELEMENTS):
        raise GenUIValidationError(
            "GENUI_VALIDATION_ERROR",
            "elements 无效",
            [("elements", f"必须为包含 1–{MAX_ELEMENTS} 个元素的对象")],
        )

    state = raw_args.get("state")
    if state is not None and not isinstance(state, Mapping):
        raise GenUIValidationError("GENUI_VALIDATION_ERROR", "state 无效", [("state", "必须为对象或 null")])
    resolved_state: Mapping[str, Any] = state if isinstance(state, Mapping) else {}

    issues: list[tuple[str, str]] = []
    for el_id, el in elements.items():
        if not isinstance(el_id, str) or not el_id.strip() or len(el_id) > 64 or el_id in FORBIDDEN_KEYS:
            issues.append((f"elements.{el_id}", "元素 ID 必须为 1–64 字符且不能为原型键"))
            continue
        if not isinstance(el, Mapping):
            issues.append((f"elements.{el_id}", "元素定义必须为对象"))
            continue
        unknown_el_keys = set(el) - _ELEMENT_KEYS
        if unknown_el_keys:
            issues.append((f"elements.{el_id}", f"元素包含未允许字段：{', '.join(sorted(unknown_el_keys))}"))
        el_type = el.get("type")
        if not isinstance(el_type, str) or el_type not in ALLOWED_COMPONENTS:
            issues.append((f"elements.{el_id}.type", "组件类型不在允许清单内"))
        if not isinstance(el.get("props"), Mapping):
            issues.append((f"elements.{el_id}.props", "props 必须为对象"))
        children = el.get("children")
        if children is not None:
            if not isinstance(children, list) or any(not isinstance(cid, str) for cid in children):
                issues.append((f"elements.{el_id}.children", "children 必须为元素 ID 字符串数组"))
            elif el_type == "Chart" and len(children) > 0:
                issues.append((f"elements.{el_id}.children", "Chart 不接受子节点"))
            else:
                for idx, cid in enumerate(children):
                    if cid not in elements:
                        issues.append((f"elements.{el_id}.children[{idx}]", "引用的子元素不存在，请在 elements 中补定义"))
        if len(issues) >= MAX_ERROR_ISSUES:
            break

    if root not in elements:
        issues.insert(0, ("root", "root 指向的元素不存在，请在 elements 中定义同名根节点"))
    if issues:
        raise GenUIValidationError("GENUI_VALIDATION_ERROR", "元素结构校验失败", issues)

    visited: set[str] = set()
    active_stack: set[str] = set()
    repeat_elements: set[str] = set()
    static_nodes = 0

    def walk_static(el_id: str, depth: int, *, under_repeat: bool) -> None:
        nonlocal static_nodes
        static_nodes += 1
        if static_nodes > MAX_RENDERED_NODES:
            invalid("elements", "组件树节点总数超过上限")
        if depth > MAX_TREE_DEPTH:
            raise GenUIValidationError(
                "GENUI_VALIDATION_ERROR",
                f"组件树深度超过上限（{MAX_TREE_DEPTH}）",
                [(f"elements.{el_id}", f"树深度超过 {MAX_TREE_DEPTH}")],
            )
        if el_id in active_stack:
            raise GenUIValidationError("GENUI_VALIDATION_ERROR", "组件引用存在循环", [(f"elements.{el_id}", "检测到循环引用")])
        active_stack.add(el_id)
        visited.add(el_id)
        has_repeat = elements[el_id].get("repeat") is not None
        if under_repeat and has_repeat:
            invalid(f"elements.{el_id}.repeat", "不支持嵌套 repeat")
        el_repeat = under_repeat or has_repeat
        if el_repeat:
            repeat_elements.add(el_id)
        for child_id in elements[el_id].get("children") or ():
            walk_static(child_id, depth + 1, under_repeat=el_repeat)
        active_stack.remove(el_id)

    walk_static(root, 1, under_repeat=False)
    orphans = [el_id for el_id in elements if el_id not in visited]
    if orphans:
        raise GenUIValidationError(
            "GENUI_VALIDATION_ERROR",
            "存在未从 root 到达的孤立元素",
            [(f"elements.{el_id}", "孤立元素") for el_id in orphans[:MAX_ERROR_ISSUES]],
        )

    control_paths: set[str] = set()
    directive_cost: dict[str, int] = {}
    for el_id, el in elements.items():
        directive_budget = [MAX_DIRECTIVE_STEPS]
        _validate_element_static(
            el_id,
            el,
            resolved_state=resolved_state,
            elements=elements,
            in_repeat=el_id in repeat_elements,
            control_paths=control_paths, directive_budget=directive_budget,
        )
        directive_cost[el_id] = MAX_DIRECTIVE_STEPS - directive_budget[0]

    # Catch missing prices before the user switches away from the initial option.
    choices = {
        pointer: node["props"]["options"] for node in elements.values()
        if node["type"] in {"Radio", "Select"} and (pointer := bound_path(node))
    }

    def check_choices(value: Any, path: str) -> None:
        if isinstance(value, dict):
            for op in ("$lookup", "$toNumber"):
                source = value.get(op)
                if not isinstance(source, dict) or not isinstance(source.get("$state"), str):
                    continue
                options = choices.get(source["$state"], ())
                if op == "$lookup":
                    if any(option not in value["map"] for option in options):
                        invalid(f"{path}.map", "$lookup.map 须覆盖全部选项")
                else:
                    for option in options:
                        resolve_value({"$toNumber": option}, state={}, path=path)
            for key, child in value.items():
                check_choices(child, f"{path}.{key}")
        elif isinstance(value, list):
            for i, child in enumerate(value):
                check_choices(child, f"{path}[{i}]")

    if choices:
        for el_id, node in elements.items():
            for key in DIRECTIVE_ALLOWED_PROPS.get(node["type"], ()):
                check_choices(node["props"].get(key), f"elements.{el_id}.props.{key}")

    rendered_nodes = 0

    def walk_rendered(el_id: str, *, item: Any = None, index: int | None = None, in_repeat: bool = False) -> None:
        nonlocal rendered_nodes
        el = elements[el_id]
        base_path = f"elements.{el_id}"
        if not eval_visible(
            el.get("visible"),
            state=resolved_state,
            item=item,
            index=index,
            in_repeat=in_repeat,
            path=f"{base_path}.visible",
        ):
            return
        rendered_nodes += 1
        if rendered_nodes > MAX_RENDERED_NODES:
            raise GenUIValidationError(
                "GENUI_VALIDATION_ERROR",
                f"初始展开后渲染节点数超过上限（{MAX_RENDERED_NODES}）",
                [(base_path, f"渲染节点超过 {MAX_RENDERED_NODES}")],
            )
        resolved_props: dict[str, Any] = {}
        bind_key = _bind_prop_key(el["type"])
        for prop_key, prop_val in el["props"].items():
            if prop_key == "dataset":
                continue
            if prop_key == bind_key and isinstance(prop_val, Mapping) and "$bindState" in prop_val:
                resolved_props[prop_key] = resolve_json_pointer(
                    resolved_state, prop_val["$bindState"], f"{base_path}.props.{prop_key}"
                )
            else:
                resolved_props[prop_key] = resolve_value(
                    prop_val,
                    state=resolved_state,
                    item=item,
                    index=index,
                    in_repeat=in_repeat,
                    path=f"{base_path}.props.{prop_key}",
                )
        validate_component(el["type"], resolved_props, el.get("children") or [], f"{base_path}.props")

        repeat_cfg = el.get("repeat")
        children = el.get("children") or ()
        if repeat_cfg is not None:
            if not isinstance(repeat_cfg, Mapping) or not isinstance(repeat_cfg.get("statePath"), str):
                raise GenUIValidationError(
                    "GENUI_VALIDATION_ERROR",
                    "repeat 必须提供 statePath",
                    [(f"{base_path}.repeat", "必须为包含 statePath 的对象")],
                )
            items = resolve_json_pointer(resolved_state, repeat_cfg["statePath"], f"{base_path}.repeat.statePath")
            if isinstance(items, list):
                for r_idx, r_item in enumerate(items):
                    for child_id in children:
                        walk_rendered(child_id, item=r_item, index=r_idx, in_repeat=True)
            return
        for child_id in children:
            walk_rendered(child_id, item=item, index=index, in_repeat=in_repeat)

    local_push_paths = {
        el.get("on", {}).get("press", {}).get("params", {}).get("statePath")
        for el in elements.values()
        if isinstance(el.get("on"), Mapping)
        and isinstance(el["on"].get("press"), Mapping)
        and el["on"]["press"].get("action") == "pushState"
        and isinstance(el["on"]["press"].get("params"), Mapping)
    }

    budget_nodes = 0
    remaining_steps = MAX_DIRECTIVE_STEPS

    def walk_budget(el_id: str) -> None:
        nonlocal budget_nodes, remaining_steps
        remaining_steps -= directive_cost[el_id]
        if remaining_steps < 0:
            invalid("elements", f"整卡最坏展开表达式求值步骤超出上限（{MAX_DIRECTIVE_STEPS}）")
        budget_nodes += 1
        if budget_nodes > MAX_RENDERED_NODES:
            raise GenUIValidationError(
                "GENUI_VALIDATION_ERROR",
                f"组件树最坏展开节点数超过上限（{MAX_RENDERED_NODES}）",
                [(f"elements.{el_id}", f"最坏展开节点超过 {MAX_RENDERED_NODES}")],
            )
        el = elements[el_id]
        children = el.get("children") or ()
        repeat_cfg = el.get("repeat")
        if isinstance(repeat_cfg, Mapping) and isinstance(repeat_cfg.get("statePath"), str):
            state_path = repeat_cfg["statePath"]
            items = resolve_json_pointer(resolved_state, state_path, f"elements.{el_id}.repeat.statePath")
            copies = len(items) if isinstance(items, list) else 0
            if state_path in local_push_paths:
                copies = max(copies, MAX_PUSH_ITEMS)
            copies = max(copies, 1)
            for _ in range(copies):
                for child_id in children:
                    walk_budget(child_id)
            return
        for child_id in children:
            walk_budget(child_id)

    walk_budget(root)
    walk_rendered(root)

    normalized_submit = validate_submit(
        raw_args.get("submit"),
        elements,
        resolved_state,
        repeat_elements=repeat_elements,
    )
    has_controls = any(el.get("type") in INTERACTIVE_CONTROL_TYPES for el in elements.values())
    mode = "interactive" if (normalized_submit is not None or has_controls) else "display"

    spec: dict[str, Any] = {"root": root, "elements": copy.deepcopy(dict(elements))}
    if state is not None:
        spec["state"] = copy.deepcopy(dict(state))
    result: dict[str, Any] = {"title": clean_title, "mode": mode, "spec": spec}
    if normalized_submit is not None:
        result["submit"] = normalized_submit
    return result


def build_ui_spec(
    assistant_message_id: str,
    tool_call_id: str,
    *,
    title: str,
    spec: Mapping[str, Any],
    mode: str = "display",
    submit: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """构建统一 ui_spec 封装。"""
    envelope: dict[str, Any] = {
        "version": GENUI_SPEC_VERSION,
        "ui_id": derive_ui_id(assistant_message_id, tool_call_id),
        "title": title,
        "mode": mode,
        "spec": copy.deepcopy(dict(spec)),
    }
    if submit is not None:
        envelope["submit"] = copy.deepcopy(dict(submit))
    return envelope


def validate_ui_spec_envelope(value: Any) -> dict[str, Any] | None:
    """校验已生成的 ui_spec 封装（用于投影层轻量复验与动作重放保护）。"""
    if not isinstance(value, Mapping) or value.get("version") != GENUI_SPEC_VERSION:
        return None
    ui_id, mode, spec = (value.get(key) for key in ("ui_id", "mode", "spec"))
    if not isinstance(ui_id, str) or not _UI_ID_PATTERN.fullmatch(ui_id):
        return None
    if mode not in ("display", "interactive") or not isinstance(spec, Mapping):
        return None
    raw_args: dict[str, Any] = {**spec, "title": value.get("title")}
    if "submit" in value and value["submit"] is not None:
        raw_args["submit"] = value["submit"]
    try:
        validated = validate_ui_spec(raw_args)
        if validated["mode"] != mode:
            return None
        envelope = {"version": GENUI_SPEC_VERSION, "ui_id": ui_id, **validated}
        return envelope if compact_json_bytes(envelope) <= MAX_CARD_BYTES else None
    except GenUIValidationError:
        return None


__all__ = [
    "ALLOWED_COMPONENTS",
    "ALLOWED_DIRECTIVES",
    "CHART_DESCRIPTION",
    "FORBIDDEN_KEYS",
    "FORBIDDEN_STYLE_OR_RAW_PROPS",
    "GENUI_REJECTED_MARKER",
    "GENUI_SPEC_VERSION",
    "GENUI_TOOL_NAMES",
    "MAX_ARGS_BYTES",
    "MAX_ASSISTANT_STEPS_BYTES",
    "MAX_ATTEMPTS_PER_USER_MESSAGE",
    "MAX_CARDS_PER_MESSAGE",
    "MAX_CARD_BYTES",
    "MAX_CONTAINER_DEPTH",
    "MAX_ELEMENTS",
    "MAX_ERROR_ISSUES",
    "MAX_RENDERED_NODES",
    "MAX_TOTAL_CARDS_BYTES",
    "MAX_TREE_DEPTH",
    "RENDER_UI_TOOL_NAME",
    "GenUIMessageBudget",
    "GenUIValidationError",
    "build_ui_spec",
    "compact_json_bytes",
    "derive_ui_id",
    "describe_genui_tool",
    "format_render_ui_receipt",
    "validate_bounded_json",
    "validate_ui_spec",
    "validate_ui_spec_envelope",
]
