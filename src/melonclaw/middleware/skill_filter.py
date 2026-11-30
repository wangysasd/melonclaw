"""请求级显式 Skill 过滤中间件；在 SkillsMiddleware 渲染前裁剪当次副本的 skills_metadata。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from langchain.agents.middleware.types import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.runnables.config import ensure_config


def _normalize_skill_names(raw: Any) -> tuple[str, ...] | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        cleaned = raw.strip()
        return (cleaned,) if cleaned else ()
    if isinstance(raw, Sequence):
        return tuple(str(item).strip() for item in raw if str(item).strip())
    return None


def _selected_skills(request: ModelRequest) -> tuple[str, ...] | None:
    """优先读取本次调用的 configurable['skills']，缺省时回退到 AgentContext.selected_skills。"""

    configurable = ensure_config().get("configurable")
    if isinstance(configurable, Mapping) and "skills" in configurable:
        selected = _normalize_skill_names(configurable.get("skills"))
        if selected is not None:
            return selected
    runtime = getattr(request, "runtime", None)
    context = getattr(runtime, "context", None)
    return _normalize_skill_names(getattr(context, "selected_skills", None))


class SkillFilterMiddleware(AgentMiddleware):
    """本轮显式指定 Skill 时，仅向 SkillsMiddleware 暴露被选中的条目，不修改 Checkpoint 状态。"""

    def _filter_request(self, request: ModelRequest) -> ModelRequest:
        selected = _selected_skills(request)
        if selected is None:
            return request
        state = request.state
        if not isinstance(state, Mapping):
            return request
        metadata = state.get("skills_metadata")
        if not isinstance(metadata, list):
            return request
        allowed = set(selected)
        filtered = [
            item
            for item in metadata
            if isinstance(item, Mapping) and str(item.get("name") or "") in allowed
        ]
        return request.override(state={**state, "skills_metadata": filtered})

    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelResponse:
        return handler(self._filter_request(request))

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        return await handler(self._filter_request(request))
