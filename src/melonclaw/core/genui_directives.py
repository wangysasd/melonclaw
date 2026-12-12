"""GenUI 初始状态表达式与内置指令求值（纯函数基础件）。"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from melonclaw.core.genui_budget import (
    GENUI_REJECTED_MARKER,
    compact_json_bytes,
)

FORBIDDEN_KEYS = frozenset({"__proto__", "constructor", "prototype"})
MAX_ARGS_BYTES = 128 * 1024
MAX_CONTAINER_DEPTH = 24
MAX_PUSH_ITEMS = 20
MAX_DIRECTIVE_STEPS = 128
MAX_DIRECTIVE_STRING_LEN = 10_000
ALLOWED_DIRECTIVES = frozenset(
    {
        "$state",
        "$item",
        "$index",
        "$format",
        "$math",
        "$cond",
        "$lookup",
        "$toNumber",
        "$concat",
        "$count",
        "$truncate",
        "$pluralize",
        "$join",
    }
)
MAX_ERROR_ISSUES = 8
_JSON_POINTER_PATTERN = re.compile(r"^(/[A-Za-z0-9_~.-]+)+$")


class GenUIValidationError(Exception):
    """GenUI 结构、组件或预算校验失败。只携带安全错误码与字段路径，不回显原始输入值。"""

    def __init__(
        self,
        code: str,
        message: str,
        issues: Sequence[tuple[str, str]] = (),
    ) -> None:
        self.code = code
        self.summary = message
        self.issues = tuple(issues[:MAX_ERROR_ISSUES])
        super().__init__(self.format_message())

    def format_message(self) -> str:
        if not self.issues:
            return f"{self.code}: {self.summary}"
        details = "; ".join(f"{path}: {hint}" for path, hint in self.issues[:MAX_ERROR_ISSUES])
        return f"{self.code}: {self.summary}（{details}）"


def is_finite_number(value: Any) -> bool:
    if type(value) is int:
        return abs(value) <= 2**53 - 1
    return isinstance(value, float) and math.isfinite(value)


def contains_directive(value: Any) -> bool:
    """检查值或其嵌套容器是否包含 `$` 指令键。"""
    if isinstance(value, Mapping):
        if any(isinstance(k, str) and k.startswith("$") for k in value):
            return True
        return any(contains_directive(v) for v in value.values())
    if isinstance(value, list):
        return any(contains_directive(item) for item in value)
    return False


def validate_bounded_json(
    value: Any,
    *,
    max_bytes: int = MAX_ARGS_BYTES,
    max_depth: int = MAX_CONTAINER_DEPTH,
    root_path: str = "",
    allow_tuple: bool = False,
    check_string: Callable[[str, str], None] | None = None,
    check_key: Callable[[str, Any, str], None] | None = None,
) -> int:
    """有界遍历校验 JSON 容器深度、数值有限性、禁止原型键与体积估算。"""

    issues: list[tuple[str, str]] = []
    estimated_bytes = 0
    stack: list[tuple[Any, int, str]] = [(value, 0, root_path)]

    while stack:
        current, depth, path = stack.pop()
        if depth > max_depth:
            raise GenUIValidationError(
                "GENUI_VALIDATION_ERROR",
                f"JSON 嵌套深度超过上限（{max_depth}）",
                [(path or "root", f"嵌套深度超过 {max_depth}")],
            )
        if current is None or isinstance(current, bool):
            estimated_bytes += 5
        elif isinstance(current, (int, float)):
            if not is_finite_number(current):
                issues.append((path or "root", "禁止 NaN 或 Infinity 数值"))
                if len(issues) >= MAX_ERROR_ISSUES:
                    break
            estimated_bytes += len(str(current))
        elif isinstance(current, str):
            if check_string is not None:
                check_string(current, path or "root")
            estimated_bytes += len(current.encode("utf-8")) + 2
        elif isinstance(current, Mapping):
            estimated_bytes += 2
            for key, item in current.items():
                if not isinstance(key, str):
                    issues.append((path or "root", "对象键必须为字符串"))
                    if len(issues) >= MAX_ERROR_ISSUES:
                        break
                    continue
                if key in FORBIDDEN_KEYS or key == GENUI_REJECTED_MARKER:
                    issues.append((f"{path}.{key}" if path else key, "禁止使用原型或系统保留键名"))
                    if len(issues) >= MAX_ERROR_ISSUES:
                        break
                    continue
                child_path = f"{path}.{key}" if path else key
                if check_key is not None:
                    check_key(key, item, child_path)
                estimated_bytes += len(key.encode("utf-8")) + 4
                stack.append((item, depth + 1, child_path))
        elif isinstance(current, list) or (allow_tuple and isinstance(current, tuple)):
            estimated_bytes += 2
            for idx in range(len(current) - 1, -1, -1):
                estimated_bytes += 1
                child_path = f"{path}[{idx}]" if path else f"[{idx}]"
                stack.append((current[idx], depth + 1, child_path))
        else:
            issues.append((path or "root", "包含不支持的非 JSON 类型"))
            if len(issues) >= MAX_ERROR_ISSUES:
                break

        if estimated_bytes > max_bytes * 2:
            raise GenUIValidationError(
                "GENUI_PAYLOAD_TOO_LARGE",
                f"工具参数超过上限（{max_bytes // 1024} KiB）",
                [(path or "args", f"体积超过 {max_bytes} 字节上限")],
            )

    if issues:
        raise GenUIValidationError("GENUI_VALIDATION_ERROR", "JSON 结构校验失败", issues)

    actual_bytes = compact_json_bytes(value)
    if actual_bytes > max_bytes:
        raise GenUIValidationError(
            "GENUI_PAYLOAD_TOO_LARGE",
            f"工具参数超过上限（{max_bytes // 1024} KiB）",
            [(root_path or "args", f"紧凑 UTF-8 JSON 体积超过 {max_bytes} 字节")],
        )
    return actual_bytes


def resolve_json_pointer(state: Mapping[str, Any], pointer: str, path: str) -> Any:
    if not isinstance(pointer, str) or not _JSON_POINTER_PATTERN.fullmatch(pointer):
        raise GenUIValidationError(
            "GENUI_VALIDATION_ERROR",
            "状态路径格式无效",
            [(path, "必须是合法的 JSON Pointer（例如 /filters/region）")],
        )
    current: Any = state
    for segment in pointer.lstrip("/").split("/"):
        unescaped = segment.replace("~1", "/").replace("~0", "~")
        if unescaped in FORBIDDEN_KEYS:
            raise GenUIValidationError(
                "GENUI_VALIDATION_ERROR",
                "状态路径包含禁止键名",
                [(path, "禁止访问原型相关路径")],
            )
        if isinstance(current, Mapping) and unescaped in current:
            current = current[unescaped]
        elif isinstance(current, list) and unescaped.isdigit():
            idx = int(unescaped)
            current = current[idx] if 0 <= idx < len(current) else None
        else:
            return None
    return current


def _string_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return ",".join(_string_value(item) for item in value)
    if isinstance(value, Mapping):
        return "[object Object]"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _consume_step(budget: list[int], path: str) -> None:
    budget[0] -= 1
    if budget[0] < 0:
        raise GenUIValidationError(
            "GENUI_VALIDATION_ERROR",
            "表达式求值步骤超出上限",
            [(path or "root", f"指令嵌套或求值步骤超过 {MAX_DIRECTIVE_STEPS}")],
        )


def _bound_string(text: str, path: str) -> str:
    if len(text) > MAX_DIRECTIVE_STRING_LEN:
        raise GenUIValidationError(
            "GENUI_VALIDATION_ERROR",
            "表达式求值结果过长",
            [(path or "root", f"字符串长度不能超过 {MAX_DIRECTIVE_STRING_LEN}")],
        )
    return text


def _eval_directive(
    expr: Mapping[str, Any],
    *,
    state: Mapping[str, Any],
    item: Any,
    index: int | None,
    in_repeat: bool,
    path: str,
    budget: list[int],
    depth: int,
) -> Any:
    _consume_step(budget, path)
    names = [key for key in expr if key.startswith("$") and key not in {"$then", "$else"}]
    if len(names) != 1 or names[0] not in ALLOWED_DIRECTIVES:
        raise GenUIValidationError("GENUI_VALIDATION_ERROR", "表达式指令无效", [(path, "需要一个已注册指令")])
    name = names[0]
    options = {
        "$cond": {"$then", "$else"},
        "$lookup": {"map"},
        "$join": {"separator"}, "$truncate": {"length", "suffix"}, "$pluralize": {"zero", "one", "other"},
        "$math": {"a", "b"}, "$format": {"value", "locale", "currency", "notation", "style", "options", "now"},
    }
    if set(expr) - {name} - options.get(name, set()):
        raise GenUIValidationError("GENUI_VALIDATION_ERROR", "表达式包含未知字段", [(path, "指令参数无效")])

    def read(key: str) -> Any:
        return resolve_value(
            expr.get(key),
            state=state,
            item=item,
            index=index,
            in_repeat=in_repeat,
            path=f"{path}.{key}",
            _budget=budget,
            _depth=depth + 1,
        )

    def reject(hint: str) -> None:
        raise GenUIValidationError("GENUI_VALIDATION_ERROR", hint, [(path, hint)])

    if name == "$state":
        return resolve_json_pointer(state, expr[name], path)
    if name in ("$item", "$index"):
        if not in_repeat:
            reject("仅允许在 repeat 作用域内读取当前项")
        if name == "$index":
            if expr[name] is not True:
                reject("$index 必须为 true")
            return index
        sub = expr[name]
        if sub == "":
            return item
        if not isinstance(sub, str):
            reject("$item 路径必须为字符串")
        if isinstance(item, Mapping):
            return resolve_json_pointer(item, "/" + sub.lstrip("/"), path)
        return None
    if name == "$cond":
        if set(expr) != {"$cond", "$then", "$else"} or expr["$cond"] is None:
            raise GenUIValidationError("GENUI_VALIDATION_ERROR", "条件表达式无效", [(path, "须提供 $cond、$then、$else")])
        condition = eval_visible(
            expr["$cond"], state=state, item=item, index=index, in_repeat=in_repeat,
            path=f"{path}.$cond", _budget=budget,
        )
        # Both branches must pass validation and count toward the card budget.
        yes, no = read("$then"), read("$else")
        if not (is_finite_number(yes) and is_finite_number(no)) and not (
            type(yes) is type(no) and isinstance(yes, (str, bool))
        ):
            raise GenUIValidationError("GENUI_VALIDATION_ERROR", "条件分支类型无效", [(path, "两支须同为数值、字符串或布尔值")])
        return yes if condition else no
    if name == "$lookup":
        table = expr.get("map")
        if not isinstance(table, dict) or not 1 <= len(table) <= 100 or any(
            not key or key.startswith("$") or key in FORBIDDEN_KEYS or not is_finite_number(val)
            for key, val in table.items()
        ):
            reject("$lookup.map 须提供 1–100 个字符串到有限数值的映射")
        key = read(name)
        if not isinstance(key, str) or key not in table:
            reject("$lookup 需要字符串键，map 须覆盖全部选项")
        return table[key]
    if name == "$toNumber":
        value = read(name)
        if isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]+(?:[.][0-9]+)?", value):
            value = float(value)
        if not is_finite_number(value) or abs(value) > 2**53 - 1:
            reject("$toNumber 需要安全范围内的数值或十进制数字字符串")
        return value
    if name == "$math":
        op, left, right = expr[name], read("a"), read("b")
        if not is_finite_number(left):
            if isinstance(left, str):
                reject("$math 参数 a 为字符串，选项请用 $lookup，数字字符串用 $toNumber，Radio/Select 保持字符串")
            reject("$math 参数 a 必须是有限数值，布尔开关请用 $cond 转为数值")
        if op == "round":
            return math.floor(left + 0.5)
        if op == "floor":
            return math.floor(left)
        if op == "ceil":
            return math.ceil(left)
        if op == "abs":
            return abs(left)
        if not is_finite_number(right):
            if isinstance(right, str):
                reject("$math 参数 b 为字符串，选项请用 $lookup，数字字符串用 $toNumber，Radio/Select 保持字符串")
            reject("$math 参数 b 必须是有限数值，布尔开关请用 $cond 转为数值")
        if op == "add":
            result = left + right
        elif op == "subtract":
            result = left - right
        elif op == "multiply":
            result = left * right
        elif op == "divide":
            result = left / right if right else 0
        elif op == "mod":
            result = math.fmod(left, right) if right else 0
        elif op == "min":
            result = min(left, right)
        elif op == "max":
            result = max(left, right)
        else:
            reject("$math 运算符无效")
        if not is_finite_number(result):
            reject("$math 结果超出数值范围")
        return result
    if name == "$format":
        if expr[name] not in ("number", "currency", "percent", "date") or "value" not in expr:
            reject("$format 格式或参数无效")
        if any(not isinstance(expr[key], str) for key in ("locale", "currency", "notation", "style") if key in expr):
            reject("$format 格式选项必须为字符串")
        # Browser Intl provides locale formatting. Validation only relies on the string type.
        return _bound_string(_string_value(read("value")), path)
    value = read(name)
    if name == "$concat":
        if not isinstance(value, list):
            reject("$concat 需要数组")
        total_len = 0
        parts: list[str] = []
        for part in value:
            part_str = _string_value(part)
            total_len += len(part_str)
            if total_len > MAX_DIRECTIVE_STRING_LEN:
                raise GenUIValidationError(
                    "GENUI_VALIDATION_ERROR",
                    "表达式求值结果过长",
                    [(path or "root", f"字符串长度不能超过 {MAX_DIRECTIVE_STRING_LEN}")],
                )
            parts.append(part_str)
        return "".join(parts)
    if name == "$count":
        return len(value.encode("utf-16-le")) // 2 if isinstance(value, str) else len(value) if isinstance(value, list) else 0
    if name == "$join":
        separator = expr.get("separator", ", ")
        if not isinstance(separator, str):
            reject("$join 分隔符必须是字符串")
        if not isinstance(value, list):
            return _bound_string(_string_value(value), path)
        total_len = 0
        parts = []
        for idx_p, part in enumerate(value):
            part_str = _string_value(part)
            total_len += len(part_str) + (len(separator) if idx_p > 0 else 0)
            if total_len > MAX_DIRECTIVE_STRING_LEN:
                raise GenUIValidationError(
                    "GENUI_VALIDATION_ERROR",
                    "表达式求值结果过长",
                    [(path or "root", f"字符串长度不能超过 {MAX_DIRECTIVE_STRING_LEN}")],
                )
            parts.append(part_str)
        return separator.join(parts)
    if name == "$truncate":
        maximum, suffix = expr.get("length", 100), expr.get("suffix", "...")
        if type(maximum) is not int or not 1 <= maximum <= 6000 or not isinstance(suffix, str):
            reject("$truncate 参数无效")
        text = _bound_string(_string_value(value), path)
        return _bound_string(text if len(text.encode("utf-16-le")) // 2 <= maximum else text[:maximum] + suffix, path)
    if not is_finite_number(value) or not all(isinstance(expr.get(key), str) for key in ("one", "other")):
        reject("$pluralize 需要数值与单复数字符串")
    zero = expr.get("zero")
    if zero is not None and not isinstance(zero, str):
        reject("$pluralize 的 zero 必须是字符串")
    if value == 0 and zero is not None:
        return _bound_string(zero, path)
    return _bound_string(f"{_string_value(value)} {expr['one' if value == 1 else 'other']}", path)


def resolve_value(
    value: Any,
    *,
    state: Mapping[str, Any],
    item: Any = None,
    index: int | None = None,
    in_repeat: bool = False,
    path: str = "",
    _budget: list[int] | None = None,
    _depth: int = 0,
) -> Any:
    if _depth > MAX_CONTAINER_DEPTH:
        raise GenUIValidationError(
            "GENUI_VALIDATION_ERROR",
            f"表达式嵌套深度超过上限（{MAX_CONTAINER_DEPTH}）",
            [(path or "root", f"嵌套深度超过 {MAX_CONTAINER_DEPTH}")],
        )
    budget = _budget if _budget is not None else [MAX_DIRECTIVE_STEPS]
    if isinstance(value, Mapping):
        if any(isinstance(k, str) and k.startswith("$") for k in value):
            result = _eval_directive(
                value, state=state, item=item, index=index, in_repeat=in_repeat, path=path, budget=budget, depth=_depth + 1,
            )
            return _bound_string(result, path) if isinstance(result, str) else result
        return {
            k: resolve_value(
                v,
                state=state,
                item=item,
                index=index,
                in_repeat=in_repeat,
                path=f"{path}.{k}" if path else k,
                _budget=budget,
                _depth=_depth + 1,
            )
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [
            resolve_value(
                v,
                state=state,
                item=item,
                index=index,
                in_repeat=in_repeat,
                path=f"{path}[{i}]",
                _budget=budget,
                _depth=_depth + 1,
            )
            for i, v in enumerate(value)
        ]
    return value


_VISIBILITY_COMPARE_OPS = frozenset({"eq", "neq", "gt", "gte", "lt", "lte"})
_MAX_VISIBILITY_DEPTH = 8
_MAX_VISIBILITY_CLAUSES = 20
_VISIBLE_HINT = (
    '必须为布尔值或条件对象，例如 {"$state":"/form/dr"}、{"$state":"/form/dr","eq":true}、'
    '{"$state":"/form/dr","not":true}、gt/gte/lt/lte 或 {"$and":[...]}/{"$or":[...]}'
)


def _js_strict_eq(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if is_finite_number(left) and is_finite_number(right):
        return left == right
    return type(left) is type(right) and left == right


def _eval_single_visible_condition(
    visible: Mapping[str, Any],
    *,
    state: Mapping[str, Any],
    item: Any,
    index: int | None,
    in_repeat: bool,
    path: str,
    budget: list[int],
) -> bool:
    _consume_step(budget, path)
    sources = [key for key in ("$state", "$item", "$index") if key in visible]
    if len(sources) != 1:
        raise GenUIValidationError("GENUI_VALIDATION_ERROR", "visible 条件格式无效", [(path, _VISIBLE_HINT)])
    source_key = sources[0]
    rest = set(visible) - {source_key}
    negate = False
    if "not" in rest:
        if type(visible["not"]) is not bool:
            raise GenUIValidationError("GENUI_VALIDATION_ERROR", "visible.not 必须为布尔值", [(f"{path}.not", "必须为布尔值")])
        negate = visible["not"]
        rest.remove("not")
    ops = [key for key in rest if key in _VISIBILITY_COMPARE_OPS]
    unknown = rest - set(ops)
    if unknown or len(ops) > 1:
        raise GenUIValidationError("GENUI_VALIDATION_ERROR", "visible 条件格式无效", [(path, _VISIBLE_HINT)])

    if source_key == "$state":
        val = resolve_json_pointer(state, visible["$state"], f"{path}.$state")
    elif source_key == "$index":
        if not in_repeat:
            raise GenUIValidationError("GENUI_VALIDATION_ERROR", "仅允许在 repeat 作用域内读取当前项", [(path, "仅允许在 repeat 作用域内使用 $index")])
        if visible["$index"] is not True:
            raise GenUIValidationError("GENUI_VALIDATION_ERROR", "$index 必须为 true", [(f"{path}.$index", "$index 必须为 true")])
        val = index
    else:
        if not in_repeat:
            raise GenUIValidationError("GENUI_VALIDATION_ERROR", "仅允许在 repeat 作用域内读取当前项", [(path, "仅允许在 repeat 作用域内使用 $item")])
        sub = visible["$item"]
        if sub == "":
            val = item
        elif isinstance(sub, str):
            val = resolve_json_pointer(item, "/" + sub.lstrip("/"), f"{path}.$item") if isinstance(item, Mapping) else None
        else:
            raise GenUIValidationError("GENUI_VALIDATION_ERROR", "$item 路径必须为字符串", [(f"{path}.$item", "$item 路径必须为字符串")])

    if not ops:
        result = bool(val)
    else:
        op = ops[0]
        rhs = resolve_value(
            visible[op], state=state, item=item, index=index, in_repeat=in_repeat, path=f"{path}.{op}", _budget=budget,
        )
        if op == "eq":
            result = _js_strict_eq(val, rhs)
        elif op == "neq":
            result = not _js_strict_eq(val, rhs)
        elif is_finite_number(val) and is_finite_number(rhs):
            if op == "gt":
                result = val > rhs
            elif op == "gte":
                result = val >= rhs
            elif op == "lt":
                result = val < rhs
            else:
                result = val <= rhs
        else:
            result = False
    return not result if negate else result


def eval_visible(
    visible: Any,
    *,
    state: Mapping[str, Any],
    item: Any,
    index: int | None,
    in_repeat: bool,
    path: str,
    _depth: int = 0,
    _budget: list[int] | None = None,
) -> bool:
    budget = _budget if _budget is not None else [MAX_DIRECTIVE_STEPS]
    if _depth > _MAX_VISIBILITY_DEPTH:
        raise GenUIValidationError(
            "GENUI_VALIDATION_ERROR",
            "visible 条件嵌套过深",
            [(path, f"visible 条件嵌套不能超过 {_MAX_VISIBILITY_DEPTH} 层")],
        )
    if visible is None:
        return True
    if isinstance(visible, bool):
        return visible
    if isinstance(visible, list):
        if not (1 <= len(visible) <= _MAX_VISIBILITY_CLAUSES):
            raise GenUIValidationError(
                "GENUI_VALIDATION_ERROR",
                "visible 条件数组长度无效",
                [(path, f"条件数组必须包含 1–{_MAX_VISIBILITY_CLAUSES} 项")],
            )
        results = [
            _eval_single_visible_condition(
                clause, state=state, item=item, index=index, in_repeat=in_repeat, path=f"{path}[{idx}]", budget=budget,
            )
            if isinstance(clause, Mapping)
            else (_raise_invalid_visible(f"{path}[{idx}]"))
            for idx, clause in enumerate(visible)
        ]
        return all(results)
    if isinstance(visible, Mapping):
        keys = set(visible)
        if keys == {"$and"} or keys == {"$or"}:
            _consume_step(budget, path)
            combinator = "$and" if "$and" in visible else "$or"
            clauses = visible[combinator]
            if not isinstance(clauses, list) or not (1 <= len(clauses) <= _MAX_VISIBILITY_CLAUSES):
                raise GenUIValidationError(
                    "GENUI_VALIDATION_ERROR",
                    "visible 组合条件无效",
                    [(f"{path}.{combinator}", f"{combinator} 必须包含 1–{_MAX_VISIBILITY_CLAUSES} 个子条件")],
                )
            evaluated = [
                eval_visible(
                    clause,
                    state=state,
                    item=item,
                    index=index,
                    in_repeat=in_repeat,
                    path=f"{path}.{combinator}[{idx}]",
                    _depth=_depth + 1,
                    _budget=budget,
                )
                for idx, clause in enumerate(clauses)
            ]
            return all(evaluated) if combinator == "$and" else any(evaluated)
        return _eval_single_visible_condition(
            visible, state=state, item=item, index=index, in_repeat=in_repeat, path=path, budget=budget,
        )
    raise GenUIValidationError("GENUI_VALIDATION_ERROR", "visible 条件格式无效", [(path, _VISIBLE_HINT)])


def _raise_invalid_visible(path: str) -> bool:
    raise GenUIValidationError("GENUI_VALIDATION_ERROR", "visible 条件格式无效", [(path, _VISIBLE_HINT)])
