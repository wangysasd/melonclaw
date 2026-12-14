"""Per-case chat cache dependencies, with no shared mutable state."""
from types import SimpleNamespace

from melonclaw.repository.resource_versions import ResourceVersions
from melonclaw.services.runtime import ChatRuntime


class CacheStorage:
    def __init__(self, revision):
        self.resource_versions = ResourceVersions()
        self.revision = revision

    async def effective_environment(self, user_id):
        return {}

    async def list_visible_skill_rows(self, user_id, **kwargs):
        return []

    async def mcp_revision(self):
        return self.revision

    async def get_user_context(self, user_id):
        return SimpleNamespace(tenant_id="system", user_id=user_id)

    async def list_visible_mcp_rows(self, user_id):
        return []


def cache_runtime(settings, *, revision, memory_store=None):
    return ChatRuntime(
        settings=settings, storage=CacheStorage(revision), checkpointer=object(),
        memory_store=memory_store, memory_service=object(), workspace_agents={},
    )
