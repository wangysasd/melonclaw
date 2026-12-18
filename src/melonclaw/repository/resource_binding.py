"""操作绑定由服务端生成，变更事务必须锁定并复核原始请求的归属。"""
import hashlib
import json
from uuid import UUID

from sqlalchemy import select

from melonclaw.database.schema import chat_conversations, chat_messages, projects, tenants, users


def binding_for(user, conversation_id, project_id, request_id, message_id):
    return dict(user_id=user.user_id, tenant_id=str(user.tenant_id), role=user.tenant_role,
                conversation_id=str(conversation_id), project_id=str(project_id or ""),
                request_id=request_id, message_id=str(message_id))


def seal_payload(binding, payload):
    """仅内部保存，不把含秘密的负载摘要发给模型或前端。"""
    data = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return {**binding, "digest": hashlib.sha256(data.encode()).hexdigest()}


def checked_binding(binding, payload, error):
    identity = {key: value for key, value in binding.items() if key != "digest"}
    if seal_payload(identity, payload) != binding:
        raise error("审批配置已变化，请重新准备。")
    return identity


async def verify_binding(conn, binding, scope, error=ValueError):
    if not binding or scope != ("global" if binding["role"] in {"admin", "owner"} else "user"):
        raise error("操作范围已变化。")
    uid = binding["user_id"]
    cid = UUID(binding["conversation_id"])
    project = UUID(binding["project_id"]) if binding["project_id"] else None
    query = (select(chat_messages.c.id).select_from(chat_conversations)
             .join(chat_messages, chat_messages.c.conversation_id == chat_conversations.c.id)
             .join(users, users.c.user_id == chat_conversations.c.user_id)
             .join(tenants, tenants.c.tenant_id == users.c.tenant_id)
             .where(users.c.user_id == uid, users.c.tenant_status == "active",
                    tenants.c.enabled.is_(True), users.c.tenant_id == binding["tenant_id"],
                    users.c.tenant_role == binding["role"], chat_conversations.c.id == cid,
                    chat_conversations.c.status == "active", chat_conversations.c.project_id == project,
                    chat_messages.c.id == UUID(binding["message_id"]), chat_messages.c.role == "user",
                    chat_messages.c.request_id == binding["request_id"]))
    if project:
        query = query.join(projects, projects.c.id == chat_conversations.c.project_id).where(
            projects.c.user_id == uid, projects.c.status == "active")
    if not await conn.scalar(query.with_for_update(read=True)):
        raise error("消息、身份或项目归属已变化，请重新提交。")
