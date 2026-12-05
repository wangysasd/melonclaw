"""活跃 LangGraph 运行的协作式排空（RunControl）注册表。"""

from __future__ import annotations

import inspect
from collections.abc import Iterator
from contextlib import contextmanager
from threading import Lock
from typing import Any

from langgraph.runtime import RunControl

_lock = Lock()
_active_controls: set[RunControl] = set()


@contextmanager
def track_run_control(control: RunControl | None = None) -> Iterator[RunControl]:
    """登记单次图执行的 RunControl，结束时自动注销。"""
    active = control if control is not None else RunControl()
    with _lock:
        _active_controls.add(active)
    try:
        yield active
    finally:
        with _lock:
            _active_controls.discard(active)


def request_drain_all(reason: str = "shutdown") -> int:
    """通知所有活跃图运行在下一个 superstep 边界安全落盘并退出。"""
    with _lock:
        controls = list(_active_controls)
    for control in controls:
        control.request_drain(reason)
    return len(controls)


def accepts_control_kwarg(fn: Any) -> bool:
    """兼容单测中未声明 control/**kwargs 参数的假 Agent。"""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return "control" in params or any(
        param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values()
    )
