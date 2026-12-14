"""单进程资源提交与内存版本发布；读取路径不访问数据库。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from functools import wraps


class ResourceVersions:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.global_version = 0
        self.failed = False
        self.user_versions: dict[str, int] = {}

    async def read(self, user_id: str) -> tuple[int, int]:
        # 写事务提交与版本发布期间禁止选中旧缓存。
        async with self.lock:
            if self.failed:
                raise RuntimeError("资源失效发布未完成，请重启服务后重试。")
            return self.global_version, self.user_versions.get(user_id, 0)

    def publish(self, user_id: str | None):
        # 同步、无 await：提交结束后即使调用方取消，也不留下未发布窗口。
        if user_id is None:
            self.global_version += 1
        else:
            self.user_versions[user_id] = self.user_versions.get(user_id, 0) + 1


@dataclass
class ResourceScope:
    """仅由写方法按可信入参或事务内的行声明。未确定范围时保守全局失效。"""
    user_id: str | None = None

    def global_change(self):
        self.user_id = None

    def user(self, user_id):
        if not user_id:
            raise ValueError("个人资源缺少归属。")
        self.user_id = str(user_id)

    def owner(self, scope, user_id):
        if scope == "user":
            self.user(user_id)
        elif scope == "global":
            self.global_change()
        else:
            raise ValueError("资源范围无效。")

    def row(self, row):
        if row is not None:
            self.owner(row["scope"], row.get("owner_user_id") or row.get("created_by"))


def resource_change(method):
    """整个事务与发布使用同一把锁。只有委托的写方法知道授权范围。"""
    @wraps(method)
    async def wrapped(self, *args, **kwargs):
        versions = self.resource_versions

        async def commit_and_publish():
            async with versions.lock:
                impact = ResourceScope()
                try:
                    return await method(self, impact, *args, **kwargs)
                finally:
                    try:
                        versions.publish(impact.user_id)
                    except BaseException:
                        versions.failed = True
                        raise

        task = asyncio.create_task(commit_and_publish())
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # 重复取消也不能让文件日志恢复或上层收尾越过提交边界。
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not task.cancelled():
                task.exception()
            raise

    return wrapped
