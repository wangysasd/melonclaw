"""累计 Agent 的自定义中间件。"""

from melonclaw.memory.middleware import MemoryScopeMiddleware
from melonclaw.middleware.attachment_hydration import (
    AttachmentHydrationMiddleware,
    AttachmentHydrationProvider,
)
from melonclaw.middleware.file_ordering import FileOperationOrderingMiddleware
from melonclaw.middleware.runtime_prompt import (
    RuntimePromptTailMiddleware,
    StaticPromptCacheMiddleware,
)
from melonclaw.middleware.skill_filter import SkillFilterMiddleware
from melonclaw.middleware.tool_selection import ToolPoolMiddleware
from melonclaw.middleware.turn_note import KnowledgeTurnNoteMiddleware
from melonclaw.middleware.user_input_guard import UserInputGuardMiddleware

__all__ = [
    "ToolPoolMiddleware",
    "FileOperationOrderingMiddleware",
    "AttachmentHydrationMiddleware",
    "AttachmentHydrationProvider",
    "MemoryScopeMiddleware",
    "RuntimePromptTailMiddleware",
    "StaticPromptCacheMiddleware",
    "SkillFilterMiddleware",
    "KnowledgeTurnNoteMiddleware",
    "UserInputGuardMiddleware",
]
