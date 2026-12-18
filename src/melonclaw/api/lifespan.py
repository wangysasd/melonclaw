"""API 应用生命周期管理。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from melonclaw.api.audit import AuditWriter
from melonclaw.api.background_stream import close_stream_tasks
from melonclaw.core.config import parse_settings, prepare_directories, settings_scope
from melonclaw.repository.task_queue import TaskExecutorUnavailable
from melonclaw.services.chat import ChatService
from melonclaw.services.knowledge_executor import KnowledgeExecutor
from melonclaw.services.task_scheduler import TaskScheduler

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """启动后台初始化任务，并在应用退出时释放资源。"""

    settings = parse_settings()
    await asyncio.to_thread(prepare_directories, settings)
    with settings_scope(settings):
        application.state.settings = settings
        writer = application.state.audit_writer = AuditWriter()
        try:
            async with _services(application):
                yield
        finally:
            application.state.audit_writer = None
            application.state.settings = None
            await writer.close()


@asynccontextmanager
async def _services(application):
    manager = ChatService()
    application.state.chat = manager
    application.state.task_scheduler = None
    application.state.knowledge_executor = None
    application.state.mcp_warmup_task = None

    async def initialize():
        await manager.initialize()
        if not manager.ready:
            return
        application.state.mcp_warmup_task = asyncio.create_task(
            manager.runtime.warmup_shared_mcp_cache()
        )
        knowledge = KnowledgeExecutor(manager.settings, manager.storage)
        application.state.knowledge_executor = knowledge
        try:
            await knowledge.start()
        except Exception:
            logger.warning("知识库执行器未就绪，请检查数据库和实例占用。")
        executor = TaskScheduler(
            manager.settings,
            manager.storage,
            manager.checkpointer,
            tracing=manager.runtime.tracing,
            mcp_tool_cache=getattr(manager.runtime, "mcp_tool_cache", None),
        )
        application.state.task_scheduler = executor
        try:
            await executor.start()
        except TaskExecutorUnavailable as exc:
            executor.error = str(exc)
            logger.warning("%s", exc)
        except Exception:
            executor.error = "任务调度启动失败，请检查数据库结构和服务配置。"
            logger.warning(executor.error)

    async def expire_environment():
        while True:
            await asyncio.sleep(60)
            if manager.runtime.ready:
                try:
                    await manager.storage.cleanup_environment_operations()
                    await manager.storage.cleanup_mcp_drafts()
                except Exception:
                    logger.warning("资源审批暂存清理未完成，下轮重试。")

    cleanup_task = asyncio.create_task(expire_environment())
    startup_task = asyncio.create_task(initialize())
    application.state.startup_task = startup_task
    try:
        yield
    finally:
        cleanup_task.cancel()
        await asyncio.gather(cleanup_task, return_exceptions=True)
        if not startup_task.done():
            startup_task.cancel()
        try:
            await startup_task
        except asyncio.CancelledError:
            pass
        warmup_task = application.state.mcp_warmup_task
        if warmup_task is not None:
            if not warmup_task.done():
                warmup_task.cancel()
            await asyncio.gather(warmup_task, return_exceptions=True)
        knowledge = application.state.knowledge_executor
        if knowledge is not None:
            await knowledge.close()
        executor = application.state.task_scheduler
        if executor is not None:
            await executor.close()
        await close_stream_tasks()
        await manager.close()
