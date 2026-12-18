"""浏览器断开只解除订阅，业务执行继续写入数据库。"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator

from melonclaw.core.run_control import request_drain_all

logger = logging.getLogger(__name__)
_tasks: set[asyncio.Task] = set()


async def close_stream_tasks(drain_timeout: float = 5.0):
    tasks = list(_tasks)
    if not tasks:
        return
    drained = request_drain_all("shutdown")
    if drained and drain_timeout > 0:
        _, pending = await asyncio.wait(tasks, timeout=drain_timeout)
        tasks = list(pending)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    # 回调可能新建首次调度前取消的清理任务。已完成任务的 done 回调可能仍在排队。
    cleanup = tuple(_tasks)
    if cleanup:
        await asyncio.gather(*cleanup, return_exceptions=True)
        _tasks.difference_update(cleanup)


def _reap(task):
    _tasks.discard(task)
    if not task.cancelled() and (exc := task.exception()) is not None:
        logger.warning("SSE 任务失败 error_type=%s", type(exc).__name__)


def _track(coro):
    task = asyncio.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_reap)
    return task


class PersistentStream:
    """订阅者只拥有读取端。启动后由生产者负责释放源与执行句柄。"""

    def __init__(self, events: AsyncIterator[bytes], on_close=None):
        self.source = events
        self.on_close = on_close
        self.queue = asyncio.Queue(maxsize=64)
        self.detached = asyncio.Event()
        self.task = None
        self.closed = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.detached.is_set():
            raise StopAsyncIteration
        if self.task is None:
            self.task = _track(self._produce())
            self.task.add_done_callback(self._ensure_closed)
        try:
            item = await self.queue.get()
        except BaseException:
            self.detached.set()
            raise
        if item is None:
            self.detached.set()
            raise StopAsyncIteration
        return item

    def _ensure_closed(self, task):
        # 停服取消可能发生在首次调度前，或恰好打断最后一次队列投递。
        if task.cancelling() and not self.detached.is_set():
            self.detached.set()
            if not self.queue.full():
                self.queue.put_nowait(None)
        if not self.closed:
            _track(self._close_source())

    async def _close_source(self):
        if self.closed:
            return
        self.closed = True
        try:
            await self.source.aclose()
        finally:
            if self.on_close:
                await self.on_close()

    async def aclose(self):
        self.detached.set()
        if self.task is None:
            await self._close_source()

    async def _deliver(self, item):
        if self.detached.is_set():
            return
        put = asyncio.create_task(self.queue.put(item))
        gone = asyncio.create_task(self.detached.wait())
        try:
            await asyncio.wait({put, gone}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            put.cancel()
            gone.cancel()
            await asyncio.gather(put, gone, return_exceptions=True)

    async def _produce(self):
        try:
            async for event in self.source:
                await self._deliver(event)
        finally:
            try:
                await self._close_source()
            finally:
                if not asyncio.current_task().cancelling():
                    await self._deliver(None)


def persistent_stream(events, *, on_close=None):
    return PersistentStream(events, on_close)
