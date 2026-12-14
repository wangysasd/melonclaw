"""部署连接参数的纯校验和驱动转换，不创建数据库连接。"""
from sqlalchemy.engine import make_url


class DatabaseConfigurationError(RuntimeError):
    """DATABASE_URL 缺失或驱动配置不符合当前应用要求。"""


def normalize_async_database_url(raw_url: str) -> str:
    """校验业务连接使用 asyncpg，并保留 URL 中的其余配置。"""

    if not raw_url.strip():
        raise DatabaseConfigurationError("未配置 DATABASE_URL。")
    try:
        url = make_url(raw_url)
    except Exception as exc:
        raise DatabaseConfigurationError("DATABASE_URL 格式无效。") from exc
    if url.drivername != "postgresql+asyncpg":
        raise DatabaseConfigurationError(
            "DATABASE_URL 必须使用 postgresql+asyncpg 驱动。"
        )
    return url.render_as_string(hide_password=False)


def derive_psycopg_database_url(raw_url: str) -> str:
    """从同一 DATABASE_URL 派生 psycopg URL，不重复维护数据库地址。"""

    async_url = normalize_async_database_url(raw_url)
    url = make_url(async_url).set(drivername="postgresql")
    return url.render_as_string(hide_password=False)
