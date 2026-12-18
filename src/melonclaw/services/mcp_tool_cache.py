"""进程内按单个 MCP 服务粒度的常驻工具发现缓存。

以单个 MCP 服务已解析连接配置与白名单的 SHA-256 指纹作为缓存键：
- 凭据、地址、传输方式或白名单任一变化自然换键，不会把旧配置或他人凭据混给当前用户；
- 相同共享 MCP 跨会话、跨用户直接 0ms 复用，某用户停用部分共享服务或新增私有服务不影响其余共享服务命中；
- 成功结果与确定性配置错误默认永不过期（常驻内存，LRU 淘汰废弃旧配置）；
- 瞬时连接/超时失败保留短冷却期（默认 60 秒）且仅隔离在单个服务，不连坐其他正常服务；
- 管理页点击刷新/测试或故障恢复时触发单服务失效与发现版本递增，仅在内存中保存哈希键与工具对象。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from time import monotonic
from typing import Any

from melonclaw.services.mcp_flights import DiscoveryFlights
from melonclaw.tool.tools import (
    DEFAULT_MCP_DISCOVERY_TIMEOUT_SECONDS,
    McpDiscoveryResult,
    discover_mcp_tools,
)

logger = logging.getLogger(__name__)

DEFAULT_SUCCESS_TTL_SECONDS: float | None = None
DEFAULT_TRANSIENT_FAILURE_TTL_SECONDS = 60.0
DEFAULT_MAX_ENTRIES = 256

McpDiscoverer = Callable[
    [dict[str, dict[str, Any]], dict[str, tuple[str, ...]] | None],
    Awaitable[McpDiscoveryResult],
]

_ServerCacheKey = tuple[str, str, str]


class DiscoveryInvalidated(RuntimeError):
    """调用方须重新读取授权配置后再试。"""


@dataclass
class _PendingDiscovery:
    task: asyncio.Task[McpDiscoveryResult]
    users: int = 0


def mcp_server_fingerprint(
    server_name: str,
    config: dict[str, Any],
    allowlist: tuple[str, ...] | None = None,
) -> str:
    """对单个 MCP 服务的已解析连接配置与工具白名单生成稳定 SHA-256 摘要。"""

    payload = {
        "name": server_name,
        "config": config,
        "allowlist": list(allowlist) if allowlist is not None else None,
    }
    encoded = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class McpToolCache:
    """按单个 MCP 服务隔离的常驻工具缓存（成功永不过期、瞬时失败冷却、同键并发合并）。"""

    def __init__(
        self,
        *,
        success_ttl_seconds: float | None = DEFAULT_SUCCESS_TTL_SECONDS,
        transient_failure_ttl_seconds: float = DEFAULT_TRANSIENT_FAILURE_TTL_SECONDS,
        discovery_timeout_seconds: float = DEFAULT_MCP_DISCOVERY_TIMEOUT_SECONDS,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        discover: McpDiscoverer | None = None,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if max_entries <= 0:
            raise ValueError("MCP 工具缓存容量必须为正数。")
        self.success_ttl_seconds = success_ttl_seconds
        self.transient_failure_ttl_seconds = transient_failure_ttl_seconds
        self.discovery_timeout_seconds = discovery_timeout_seconds
        self.max_entries = max_entries
        self._custom_discover = discover
        self._clock = clock
        self._cache: OrderedDict[_ServerCacheKey, tuple[float | None, McpDiscoveryResult]] = (
            OrderedDict()
        )
        self._pending = DiscoveryFlights()
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._recovery_epoch = 0
        self._global_epoch = 0
        self._personal_epochs = {}

    def epoch_for(self, user_id):
        return self._global_epoch, self._personal_epochs.get(f"user:{user_id}", 0)

    def _advance(self, domain):
        self._recovery_epoch += 1
        if not domain or domain == "global":
            self._global_epoch = self._recovery_epoch
            self._personal_epochs.clear()
        else:
            self._personal_epochs[domain] = self._recovery_epoch

    @property
    def recovery_epoch(self) -> int:
        """手动失效或故障服务恢复时递增，用于通知上层 Agent 缓存重建。"""
        return self._recovery_epoch

    async def _discover_one(
        self,
        server_name: str,
        config: dict[str, Any],
        allowlist: tuple[str, ...] | None,
    ) -> McpDiscoveryResult:
        single_servers = {server_name: config}
        single_allowlists = {server_name: allowlist} if allowlist is not None else None
        if self._custom_discover is not None:
            return await self._custom_discover(single_servers, single_allowlists)
        return await discover_mcp_tools(
            single_servers,
            single_allowlists,
            timeout_seconds=self.discovery_timeout_seconds,
        )

    def _is_expired(self, expires_at: float | None) -> bool:
        return expires_at is not None and expires_at <= self._clock()

    async def _run_one(
        self,
        key: _ServerCacheKey,
        entry: _PendingDiscovery,
        server_name: str,
        config: dict[str, Any],
        allowlist: tuple[str, ...] | None,
        *,
        had_transient_failure: bool,
    ) -> McpDiscoveryResult:
        try:
            result = await self._discover_one(server_name, config, allowlist)
            if self._pending.get(key) is not entry:
                raise DiscoveryInvalidated("MCP 发现已失效，请重新读取配置。")
            if result.transient_failures:
                ttl: float | None = self.transient_failure_ttl_seconds
                should_cache = ttl > 0
            else:
                ttl = self.success_ttl_seconds
                should_cache = ttl is None or ttl > 0
                if had_transient_failure:
                    self._advance(key[1])
            if should_cache:
                expires_at = None if ttl is None else self._clock() + ttl
                self._cache[key] = (expires_at, result)
                self._cache.move_to_end(key)
                while len(self._cache) > self.max_entries:
                    self._cache.popitem(last=False)
            return result
        finally:
            if self._pending.get(key) is entry:
                self._pending.pop(key, None)

    async def _get_or_discover_one(
        self,
        domain: str,
        server_name: str,
        config: dict[str, Any],
        allowlist: tuple[str, ...] | None,
    ) -> McpDiscoveryResult:
        key: _ServerCacheKey = (server_name, domain, mcp_server_fingerprint(server_name, config, allowlist))
        had_transient_failure = False
        cached = self._cache.get(key)
        if cached is not None:
            expires_at, result = cached
            if not self._is_expired(expires_at):
                self._cache.move_to_end(key)
                return result
            had_transient_failure = bool(result.transient_failures)
            self._cache.pop(key, None)

        entry = self._pending.get(key)
        if entry is None:
            entry = _PendingDiscovery(task=None)  # type: ignore[arg-type]
            self._pending.start(key, entry,
                self._run_one(
                    key,
                    entry,
                    server_name,
                    config,
                    allowlist,
                    had_transient_failure=had_transient_failure,
                )
            )
        entry.users += 1
        try:
            return await asyncio.shield(entry.task)
        finally:
            await self._pending.release(key, entry)

    async def get_or_discover(
        self,
        servers: dict[str, dict[str, Any]],
        allowlists: dict[str, tuple[str, ...]] | None = None,
        *, domains: dict[str, str] | None = None,
    ) -> McpDiscoveryResult:
        """按单个 MCP 服务并发查缓存，仅对冷未命中或已过冷却期的服务执行发现。"""

        if not servers:
            return McpDiscoveryResult()
        names = list(servers)
        per_server = await asyncio.gather(
            *(
                self._get_or_discover_one(
                    (domains or {}).get(name, "global"), name,
                    servers[name],
                    (allowlists or {}).get(name),
                )
                for name in names
            )
        )
        if len(per_server) == 1:
            return per_server[0]
        tools = []
        catalog: dict[str, tuple[str, ...]] = {}
        failures: dict[str, str] = {}
        transient: set[str] = set()
        for item in per_server:
            tools.extend(item.tools)
            catalog.update(item.catalog)
            failures.update(item.failures)
            transient.update(item.transient_failures)
        return McpDiscoveryResult(tuple(tools), catalog, failures, frozenset(transient))

    def invalidate_server(self, server_name: str, *, domain=None) -> bool:
        """同步撤销代次。旧 entry 仍受 flights 监管，不能回填或删掉新 entry。"""
        changed = False
        for mapping in (self._cache, self._pending):
            for key in list(mapping):
                if key[0] == server_name and (domain is None or key[1] == domain):
                    mapping.pop(key)
                    changed = True
        # 管理刷新还须覆盖工具已被 LRU 淘汰但 Agent 仍常驻的情况。
        if changed or domain is not None:
            self._advance(domain)
        return changed

    def schedule_warmup(
        self,
        servers: dict[str, dict[str, Any]],
        allowlists: dict[str, tuple[str, ...]] | None = None,
        *, domains: dict[str, str] | None = None,
    ) -> asyncio.Task[None] | None:
        """在后台异步预热指定 MCP 服务，不阻塞调用方且不向日志输出配置或凭据。"""

        if not servers:
            return None

        async def _runner() -> None:
            try:
                await self.get_or_discover(servers, allowlists, domains=domains)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 后台预热失败不中断业务主链路
                logger.warning("后台预热 MCP 缓存未完成，将在会话构建时按需发现。")

        task = asyncio.create_task(_runner())
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    async def close(self) -> None:
        """关闭运行时前取消进行中的发现和后台预热任务并清空缓存。"""

        bg_tasks = list(self._background_tasks)
        for task in bg_tasks:
            task.cancel()
        await asyncio.gather(*bg_tasks, return_exceptions=True)
        self._background_tasks.clear()

        await self._pending.close()
        self._cache.clear()
