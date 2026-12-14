"""系统内置租户标识。"""

DEFAULT_TENANT_ID = "default"
DEFAULT_TENANT_NAME = "普通用户"


def is_system_admin(user_id: str, tenant_id: str) -> bool:
    """按当前身份校验系统权限，不读取租户资源角色。"""
    return user_id == "admin" and tenant_id == "system"
