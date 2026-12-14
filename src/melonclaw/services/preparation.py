"""本次准备调用独享的可信领域上下文；不跨请求或执行流缓存身份。"""

from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID

from melonclaw.repository import ConversationBusyError, ConversationNotFoundError, UserContext


@dataclass(frozen=True)
class PreparationContext:
    user: UserContext
    conversation: dict
    project: dict | None


async def prepare_context(
    conversations, conversation_id: UUID, user_id: str, user=None, *, storage=None
):
    context = user or await conversations.resolve_user(user_id)
    if context.user_id != user_id:
        raise ValueError("当前用户已变化。")
    storage = storage or conversations.runtime.require_ready()
    conversation = await storage.get_conversation(conversation_id, user_id)
    if conversation is None:
        raise ConversationNotFoundError
    if conversation["user_id"] != user_id:
        raise ConversationNotFoundError
    project = None
    if conversation["project_id"] is not None:
        if not conversation.get("project_name") or not conversation.get("workdir_path"):
            raise ConversationNotFoundError
        project = {
            "id": conversation["project_id"],
            "user_id": user_id,
            "name": conversation["project_name"],
            "workdir_path": conversation["workdir_path"],
        }
    return PreparationContext(context, conversation, project)


@dataclass
class RecoveryLease:
    connection: object
    transferred: bool = False

    def handoff(self, result):
        self.transferred = isinstance(result, tuple)
        return result


@asynccontextmanager
async def recovery_lock(storage, conversation_id):
    """准备失败或只返回回执时本地释放，成功后由执行流释放。"""
    connection = await storage.try_advisory_lock(conversation_id)
    if connection is None:
        raise ConversationBusyError("当前会话正在处理另一条消息，请稍候。")
    lease = RecoveryLease(connection)
    try:
        yield lease
    finally:
        if not lease.transferred:
            await storage.release_advisory_lock(connection, conversation_id)
