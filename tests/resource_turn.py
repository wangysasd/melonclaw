"""在真实消息短事务中暂存聊天输入。"""
from uuid import UUID


async def resource_turn(repo, context, clean, *, environment=None, mcp=None):
    user = await repo.get_user_context(context.user_id)
    pair = await repo.create_message_pair(
        UUID(context.conversation_id), context.user_id, None, context.request_id, clean,
        attachment_ids=[], model_id="offline", model_provider="offline", model_name="offline",
        model_display_name="offline", model_supports_image=False, max_attachment_count=2, max_total_bytes=100,
        resource_drafts=(user, environment, mcp))
    context.user_message_id = str(pair.user_message["id"])
