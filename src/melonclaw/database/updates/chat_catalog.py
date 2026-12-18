"""退役解析模型和 Cookie 会话。仅转换能证明来源与语义的旧嵌入空间。"""

from sqlalchemy import text

from melonclaw.core.config import load_settings
from melonclaw.core.knowledge_embedding import embedding_config_id
from melonclaw.database.errors import DatabaseSchemaError
from melonclaw.database.knowledge_schema import SEARCH_VIEW_SQL


async def _verified_embedding(conn):
    rows = (await conn.execute(text("""
        SELECT m.model_name,p.base_url,
            m.id='ee5aba4a-8f73-4c87-866f-19b5dc0d1024' AND m.model_key='knowledge-embedding-bge-m3'
            AND m.provider_key='knowledge-embedding-internal' AND m.purpose='embedding'
            AND m.scope='global' AND m.source_type='system' AND m.created_by='admin'
            AND NOT m.is_default AND m.context_window IS NULL AND m.input_modalities='["text"]'::jsonb
            AND p.provider_type='openai_compatible' AND p.scope='global' AND p.source_type='system'
            AND p.created_by='admin' AND p.api_key IS NULL AND coalesce(p.api_key_env,'')=''
            AND p.request_headers='{}'::jsonb AND p.extra_config='{}'::jsonb
            AND p.models_endpoint IS NULL AS verified
        FROM model_configs m FULL JOIN model_providers p USING(provider_key)
        WHERE m.purpose='embedding' OR p.provider_key='knowledge-embedding-internal'
            OR m.id='ee5aba4a-8f73-4c87-866f-19b5dc0d1024' OR m.model_key='knowledge-embedding-bge-m3'
    """))).all()
    if await conn.scalar(text("""
        SELECT EXISTS(SELECT FROM knowledge_bases WHERE
            embedding_model_id <> 'ee5aba4a-8f73-4c87-866f-19b5dc0d1024')
        OR EXISTS(SELECT FROM provider_user_keys WHERE provider_key='knowledge-embedding-internal')
        OR EXISTS(SELECT FROM knowledge_bases b JOIN model_configs m ON b.parser_model_id=m.id
                  WHERE m.purpose <> 'document_parser')
    """)):
        raise DatabaseSchemaError("旧知识库引用或凭据异常，须离线核对并重建向量。")
    if not rows:
        return None
    if len(rows) != 1 or not rows[0].verified:
        raise DatabaseSchemaError("无法确认旧嵌入来源，拒绝删除或重标已有向量。")
    from dataclasses import replace
    settings = load_settings()
    old = replace(settings, knowledge_embedding_url=rows[0].base_url,
                  knowledge_embedding_model_name=rows[0].model_name)
    try:
        identifier = embedding_config_id(settings)
        historical = embedding_config_id(old)
    except ValueError:
        raise DatabaseSchemaError("嵌入配置无效，无法验证旧向量空间。") from None
    if identifier != historical:
        raise DatabaseSchemaError("旧嵌入端点或模型与开发配置不匹配，请先重建向量。")
    return identifier


async def upgrade(conn):
    if await conn.scalar(text("""
        SELECT EXISTS(SELECT FROM unnest(ARRAY['auth_sessions','knowledge_search_chunks',
             'knowledge_bases','model_configs','model_providers','provider_user_keys']) AS t(name)
             WHERE to_regclass(format('%I.%I',current_schema(),name)) IS NULL)
    """)):
        raise DatabaseSchemaError("目标 schema 缺少升级所需的历史对象。")
    identifier = await _verified_embedding(conn)
    if await conn.scalar(text("SELECT EXISTS(SELECT FROM model_configs WHERE purpose='document_parser')")):
        await conn.execute(text("""
            CREATE TABLE retired_parser_models_20261213 AS
            SELECT m.*, ARRAY(SELECT id FROM knowledge_bases WHERE parser_model_id=m.id) AS base_ids
            FROM model_configs m WHERE purpose='document_parser'
        """))
        await conn.execute(text("REVOKE ALL ON retired_parser_models_20261213 FROM PUBLIC"))
    await conn.execute(text("ALTER TABLE knowledge_bases ADD COLUMN embedding_config_id varchar(64)"))
    if identifier:
        await conn.execute(text("UPDATE knowledge_bases SET embedding_config_id=:identifier"),
                           {"identifier": identifier})
    for statement in (
        "DROP VIEW knowledge_search_chunks",
        "ALTER TABLE knowledge_bases DROP COLUMN embedding_model_id, DROP COLUMN parser_model_id, "
        "ALTER COLUMN embedding_config_id SET NOT NULL, ADD CONSTRAINT ck_kb_embedding_config "
        "CHECK (embedding_config_id ~ '^[0-9a-f]{64}$')",
        "CREATE INDEX ix_knowledge_bases_embedding_config ON knowledge_bases(embedding_config_id)",
        SEARCH_VIEW_SQL,
        "DELETE FROM model_configs WHERE purpose IN ('embedding','document_parser')",
        "DELETE FROM model_providers WHERE provider_key='knowledge-embedding-internal'",
        "ALTER TABLE model_configs DROP COLUMN purpose, ALTER COLUMN context_window SET NOT NULL, "
        "ALTER COLUMN context_window DROP DEFAULT",
        "ALTER TABLE model_configs ADD CONSTRAINT ck_model_configs_context_window CHECK (context_window>0)",
        "CREATE UNIQUE INDEX ux_model_configs_is_default ON model_configs(is_default) "
        "WHERE is_default IS TRUE AND scope='global'",
        "CREATE UNIQUE INDEX ux_model_configs_user_default ON model_configs(created_by) "
        "WHERE is_default IS TRUE AND scope='user'",
        "DROP TABLE auth_sessions",
    ):
        await conn.execute(text(statement))
