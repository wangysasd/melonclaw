"""数据库表名和默认值常量。"""

from __future__ import annotations

BUSINESS_TABLES = (
    "knowledge_bases", "knowledge_members", "knowledge_documents",
    "knowledge_document_revisions", "knowledge_document_texts", "knowledge_chunks",
    "knowledge_jobs", "knowledge_events",
    "tasks", "task_runs", "task_operations",
    "tenants",
    "users",
    "user_phones",
    "sms_challenges",
    "sms_quotas",
    "registration_verifications",
    "projects",
    "chat_conversations",
    "chat_messages",
    "conversation_artifacts",
    "user_interactions",
    "conversation_pending_interactions",
    "chat_attachments",
    "chat_message_attachments",
    "memory_events",
    # 资源表同样由 schema.py 派生，必须一起纳入 verify_schema 的列校验：
    # create_all 不会修补已有表，漏检会让结构漂移一路带到种子 INSERT 才以
    # 裸数据库错误暴露（例如 model_configs 缺 is_default 列）。
    "environment_variables", "environment_operations",
    "skills",
    "skill_user_states",
    "mcp_servers",
    "mcp_user_preferences",
    "mcp_install_drafts",
    "model_providers",
    "model_configs",
    "provider_user_keys",
    "reports",
    "report_events",
)
CHECKPOINT_TABLES = (
    "checkpoint_migrations",
    "checkpoints",
    "checkpoint_blobs",
    "checkpoint_writes",
)
STORE_TABLES = (
    "store_migrations",
    "store",
)
