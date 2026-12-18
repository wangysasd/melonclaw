"""按序执行的、保留已有数据的数据库升级步骤。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncConnection

from melonclaw.database.updates.account_management import upgrade as account_management
from melonclaw.database.updates.chat_catalog import upgrade as chat_catalog
from melonclaw.database.updates.chat_message_ui_specs import (
    upgrade as chat_message_ui_specs,
)
from melonclaw.database.updates.default_tenant import upgrade as default_tenant
from melonclaw.database.updates.deleted_phone_tail import upgrade as deleted_phone_tail
from melonclaw.database.updates.environment import upgrade as environment
from melonclaw.database.updates.execution_projection import upgrade as execution_projection
from melonclaw.database.updates.knowledge import upgrade as knowledge
from melonclaw.database.updates.knowledge_moderation import upgrade as knowledge_moderation
from melonclaw.database.updates.model_keys import upgrade as model_keys
from melonclaw.database.updates.model_purpose import upgrade as model_purpose
from melonclaw.database.updates.parser_model import upgrade as parser_model
from melonclaw.database.updates.pending_interactions import upgrade as pending_interactions
from melonclaw.database.updates.phone_binding_verification_id import (
    upgrade as phone_binding_verification_id,
)
from melonclaw.database.updates.registration_verification import (
    upgrade as registration_verification,
)
from melonclaw.database.updates.reports import upgrade as reports
from melonclaw.database.updates.resource_bindings import upgrade as resource_bindings
from melonclaw.database.updates.sms_auth import upgrade as sms_auth
from melonclaw.database.updates.sms_reset_password import upgrade as sms_reset_password
from melonclaw.database.updates.task_center import upgrade as task_center
from melonclaw.database.updates.task_reliability import upgrade as task_reliability
from melonclaw.database.updates.task_setup_instruction import upgrade as task_setup_instruction


@dataclass(frozen=True)
class SchemaUpdate:
    update_id: str
    description: str
    upgrade: Callable[[AsyncConnection], Awaitable[None]]


UPDATES = (
    SchemaUpdate(
        update_id="20261006_account_management",
        description="账户管理与 Cookie 登录",
        upgrade=account_management,
    ),
    SchemaUpdate("20261010_task_center", "任务中心三表与固定会话", task_center),
    SchemaUpdate("20261015_task_reliability", "移除任务通知与操作回执保留策略", task_reliability),
    SchemaUpdate("20261017_environment", "环境变量资源与聊天审批操作", environment),
    SchemaUpdate("20261117_knowledge", "知识库八张表与检索视图", knowledge),
    SchemaUpdate("20261117_model_purpose", "已有模型补上用途并调整默认索引", model_purpose),
    SchemaUpdate("20261117_parser_model", "知识库补上与本地一致的解析模型列", parser_model),
    SchemaUpdate(
        "20261126_knowledge_moderation",
        "知识库事件增加停用和恢复",
        knowledge_moderation,
    ),
    SchemaUpdate(
        "20261126_registration_verification",
        "自助注册的手机号核验留痕",
        registration_verification,
    ),
    SchemaUpdate("20261126_reports", "投诉举报工单与处理记录", reports),
    SchemaUpdate("20261126_sms_auth", "手机号绑定、短信验证请求与发送配额", sms_auth),
    SchemaUpdate(
        "20261128_sms_reset_password",
        "短信验证请求支持找回密码用途",
        sms_reset_password,
    ),
    SchemaUpdate("20261129_default_tenant", "新增自助注册默认租户", default_tenant),
    SchemaUpdate("20261129_deleted_phone_tail", "保留已删除用户手机号尾号", deleted_phone_tail),
    SchemaUpdate(
        "20261129_phone_binding_verification_id",
        "保留手机号绑定验证编号",
        phone_binding_verification_id,
    ),
    SchemaUpdate("20261207_task_setup_instruction", "任务设置消息仅保留任务要求", task_setup_instruction),
    SchemaUpdate(
        "20261211_chat_message_ui_specs",
        "聊天消息独立保存 GenUI 卡片配置",
        chat_message_ui_specs,
    ),
    SchemaUpdate("20261213_01_model_keys", "统一聊天及任务模型键", model_keys),
    SchemaUpdate("20261213_02_chat_catalog", "固定嵌入空间和聊天目录，移除历史会话表", chat_catalog),
    SchemaUpdate("20261213_03_resource_bindings", "聊天资源绑定真实请求消息", resource_bindings),
    SchemaUpdate("20261213_04_pending_interactions", "待交互只读投影", pending_interactions),
    SchemaUpdate("20261213_05_execution_projection", "聊天执行快照及任务历史摘要", execution_projection),
)
