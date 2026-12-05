"""每轮刷新已授权快照的 Skill 摘要，并以精简模板在静态前缀区渲染 Skill 列表。"""

from collections.abc import Sequence

from deepagents.backends.protocol import BackendProtocol
from deepagents.middleware.skills import SkillsMiddleware, SkillsState
from langchain.agents.middleware import AgentMiddleware
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime

COMPACT_SKILLS_SYSTEM_PROMPT = """## Skills System

{skills_locations}{skills_load_warnings}
**可用技能（按需渐进式加载）：**

{skills_list}

使用规则：任务匹配某技能时，先用 `read_file` 读取该技能的完整 `SKILL.md`（截断时用 `offset`/`limit` 读完）再按步骤执行；引用附带脚本或参考文件时使用清单中的绝对路径。"""


class StaticSkillsMiddleware(SkillsMiddleware):
    """使用精简中文模板，并显式保留在动态日期/记忆中间件之前的 Skill 渲染器。

    使用独立类名（``name == "StaticSkillsMiddleware"``），避免 ``create_deep_agent``
    按 ``"SkillsMiddleware"`` 槽位将其重排到尾部动态中间件之后而破坏前缀缓存。
    """

    def __init__(
        self,
        *,
        backend: BackendProtocol,
        sources: Sequence[str],
        system_prompt: str = COMPACT_SKILLS_SYSTEM_PROMPT,
    ) -> None:
        super().__init__(backend=backend, sources=list(sources), system_prompt=system_prompt)


class SkillRefreshMiddleware(AgentMiddleware):
    state_schema = SkillsState

    def __init__(self, backend, sources, *, cache_snapshot: bool = False):
        self.loader = SkillsMiddleware(backend=backend, sources=sources, system_prompt=None)
        self._cache_snapshot = cache_snapshot
        self._cached_update: dict | None = None

    @staticmethod
    def _copy_update(update: dict) -> dict:
        copied = {"skills_load_errors": [], **update}
        if isinstance(copied.get("skills_metadata"), list):
            copied["skills_metadata"] = list(copied["skills_metadata"])
        return copied

    def before_agent(self, state, runtime: Runtime, config: RunnableConfig):
        # 不传旧的 skills_metadata；框架自己的 SkillsMiddleware 负责 prompt 渲染。
        if self._cache_snapshot and self._cached_update is not None:
            return self._copy_update(self._cached_update)
        update = self.loader.before_agent({}, runtime, config)
        if self._cache_snapshot:
            self._cached_update = update
        return self._copy_update(update)

    async def abefore_agent(self, state, runtime: Runtime, config: RunnableConfig):
        if self._cache_snapshot and self._cached_update is not None:
            return self._copy_update(self._cached_update)
        update = await self.loader.abefore_agent({}, runtime, config)
        if self._cache_snapshot:
            self._cached_update = update
        return self._copy_update(update)
