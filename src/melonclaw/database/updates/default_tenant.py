"""补录自助注册默认租户，不改变现有账户归属。"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from melonclaw.core.tenants import DEFAULT_TENANT_ID, DEFAULT_TENANT_NAME


async def upgrade(connection: AsyncConnection) -> None:
    row = (await connection.execute(text(
        "SELECT tenant_id, tenant_name_zh, enabled FROM tenants "
        "WHERE tenant_id = :tenant_id OR tenant_name_zh = :name"
    ), {"tenant_id": DEFAULT_TENANT_ID, "name": DEFAULT_TENANT_NAME})).mappings().all()
    if row:
        if len(row) != 1 or row[0]["tenant_id"] != DEFAULT_TENANT_ID or row[0]["tenant_name_zh"] != DEFAULT_TENANT_NAME or not row[0]["enabled"]:
            raise RuntimeError("默认租户 ID 或名称已被占用，请先处理冲突后重试升级。")
        return
    await connection.execute(text(
        "INSERT INTO tenants (tenant_id, tenant_name_zh, enabled, created_at, updated_at) "
        "VALUES (:tenant_id, :name, true, now(), now())"
    ), {"tenant_id": DEFAULT_TENANT_ID, "name": DEFAULT_TENANT_NAME})
