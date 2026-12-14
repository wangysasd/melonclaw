"""三个聊天资源入口共享服务端身份、项目和真实用户消息校验。"""
from uuid import UUID

from melonclaw.repository.resource_binding import binding_for


async def resource_context(storage, resolve_user, context, error):
    if not context or not context.conversation_id or not context.user_message_id or not context.request_id:
        raise error("需要有效的聊天消息。")
    user = await resolve_user(context.user_id)
    if not user or user.user_id != context.user_id or str(user.tenant_id) != str(context.tenant_id):
        raise error("用户归属已变化。")
    cid = UUID(context.conversation_id)
    conversation = await storage.get_conversation(cid, user.user_id)
    project = context.project_id or ""
    if not conversation or str(conversation.get("project_id") or "") != project:
        raise error("当前会话或项目归属已变化。")
    if project and not await storage.get_project(UUID(project), user.user_id):
        raise error("项目已失效。")
    message = await storage.get_request_user_message(cid, user.user_id, context.request_id)
    if not message or str(message["id"]) != str(context.user_message_id):
        raise error("操作不属于当前消息。")
    return user, binding_for(user, cid, project, context.request_id, message["id"])
