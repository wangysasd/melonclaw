"""固定嵌入标识。无模型目录读写。"""

from melonclaw.core.knowledge_embedding import embedding_config_id


class KnowledgeEmbeddingRepositoryMixin:
    async def fixed_embedding_config_id(self, settings):
        return embedding_config_id(settings)
