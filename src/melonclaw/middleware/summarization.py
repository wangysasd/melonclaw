"""让官方摘要在计数前先按可见工具池过滤，并可选先行清理早期工具输出。"""

from deepagents.middleware.summarization import SummarizationMiddleware
from langchain.agents.middleware import ContextEditingMiddleware

from melonclaw.middleware.tool_selection import ToolPoolMiddleware


class ToolPoolSummarizationMiddleware(SummarizationMiddleware):
    def __init__(
        self,
        model,
        *,
        tool_pool: ToolPoolMiddleware | None = None,
        context_editing: ContextEditingMiddleware | None = None,
        **kwargs,
    ):
        super().__init__(model=model, **kwargs)
        self.tool_pool = tool_pool
        self.context_editing = context_editing

    @property
    def name(self) -> str:
        # Deep Agents 按名称原位替换；沿用默认插槽，避免叠加第二个摘要实例。
        return "SummarizationMiddleware"

    def wrap_model_call(self, request, handler):
        if self.tool_pool is not None:
            request = self.tool_pool.filter_request(request)
        if self.context_editing is not None:
            return self.context_editing.wrap_model_call(
                request,
                lambda edited: super(ToolPoolSummarizationMiddleware, self).wrap_model_call(edited, handler),
            )
        return super().wrap_model_call(request, handler)

    async def awrap_model_call(self, request, handler):
        if self.tool_pool is not None:
            request = self.tool_pool.filter_request(request)
        if self.context_editing is not None:
            async def _summarize(edited):
                return await super(ToolPoolSummarizationMiddleware, self).awrap_model_call(edited, handler)

            return await self.context_editing.awrap_model_call(request, _summarize)
        return await super().awrap_model_call(request, handler)
