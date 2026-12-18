"""跨会话单服务 MCP 工具发现缓存的常驻复用、隔离失效、冷却恢复、并发合并与取消语义测试。"""

from __future__ import annotations

import asyncio

import pytest

from melonclaw.services.mcp_tool_cache import McpToolCache
from melonclaw.tool.tools import McpDiscoveryResult


def _server(
    url: str = "https://mcp.test/rpc",
    token: str = "tok-a",
    name: str = "demo",
) -> dict[str, dict[str, object]]:
    return {
        name: {
            "transport": "http",
            "url": url,
            "headers": {"Authorization": f"Bearer {token}"},
        }
    }


def test_single_server_cache_is_permanent_and_invalidates_only_changed_server():
    calls: list[str] = []

    async def discover(servers, allowlists):
        name = next(iter(servers))
        calls.append(name)
        return McpDiscoveryResult(catalog={name: (f"{name}_tool_{len(calls)}",)})

    now = [100.0]
    cache = McpToolCache(discover=discover, clock=lambda: now[0])

    async def run():
        both = {**_server("https://a.test", "tok-a", "srv_a"), **_server("https://b.test", "tok-b", "srv_b")}
        first = await cache.get_or_discover(both, {"srv_a": ("a",)})
        assert sorted(calls) == ["srv_a", "srv_b"]
        assert set(first.catalog) == {"srv_a", "srv_b"}

        # 经过很久（远超 10 分钟）；非 MCP 全局版本推进由 test_agent_cache 的实际运行时测试覆盖：未改动服务永不过期、0 次新发现
        now[0] += 86400.0
        second = await cache.get_or_discover(both, {"srv_a": ("a",)})
        assert second.catalog == first.catalog
        assert len(calls) == 2

        # 某用户关闭 srv_b 只用 srv_a：直接复用 srv_a 缓存
        only_a = await cache.get_or_discover(_server("https://a.test", "tok-a", "srv_a"), {"srv_a": ("a",)})
        assert only_a.catalog == {"srv_a": first.catalog["srv_a"]}
        assert len(calls) == 2

        # 变更 srv_b 凭据：只重新发现 srv_b，srv_a 保持命中
        changed_b = {**_server("https://a.test", "tok-a", "srv_a"), **_server("https://b.test", "tok-b2", "srv_b")}
        third = await cache.get_or_discover(changed_b, {"srv_a": ("a",)})
        assert calls == ["srv_a", "srv_b", "srv_b"]
        assert third.catalog["srv_a"] == first.catalog["srv_a"]
        assert third.catalog["srv_b"] != first.catalog["srv_b"]

        # 变更 srv_a 白名单：只重新发现 srv_a
        await cache.get_or_discover(changed_b, {"srv_a": ("a", "a2")})
        assert calls == ["srv_a", "srv_b", "srv_b", "srv_a"]

        # 空服务列表不触发发现也不写入缓存
        empty = await cache.get_or_discover({}, {})
        assert empty == McpDiscoveryResult()
        assert len(calls) == 4

    asyncio.run(run())


def test_single_server_transient_failure_isolated_and_recovers_with_epoch_bump():
    flaky_calls = 0
    ok_calls = 0

    async def discover(servers, allowlists):
        nonlocal flaky_calls, ok_calls
        name = next(iter(servers))
        if name == "ok":
            ok_calls += 1
            return McpDiscoveryResult(catalog={"ok": ("ok_tool",)})
        if name == "cfg_err":
            return McpDiscoveryResult(
                failures={"cfg_err": "凭据或配置无法解析，请检查配置。"},
                transient_failures=frozenset(),
            )
        flaky_calls += 1
        if flaky_calls == 1:
            return McpDiscoveryResult(
                failures={"flaky": "连接超时"},
                transient_failures=frozenset({"flaky"}),
            )
        return McpDiscoveryResult(catalog={"flaky": ("recovered",)})

    now = [0.0]
    cache = McpToolCache(
        transient_failure_ttl_seconds=60.0,
        discover=discover,
        clock=lambda: now[0],
    )

    async def run():
        servers = {
            **_server("https://ok.test", name="ok"),
            **_server("https://cfg.test", name="cfg_err"),
            **_server("https://flaky.test", name="flaky"),
        }
        r1 = await cache.get_or_discover(servers)
        assert r1.catalog == {"ok": ("ok_tool",)}
        assert r1.transient_failures == frozenset({"flaky"})
        assert "cfg_err" in r1.failures and "cfg_err" not in r1.transient_failures
        assert (ok_calls, flaky_calls) == (1, 1)
        assert cache.recovery_epoch == 0

        # 冷却期内（<60s）：3 个服务均命中，不重连
        now[0] = 59.0
        r2 = await cache.get_or_discover(servers)
        assert r2.transient_failures == frozenset({"flaky"})
        assert (ok_calls, flaky_calls) == (1, 1)

        # 超过 60s 冷却：仅重探 flaky，ok 和 cfg_err 永不过期不被连坐；恢复后 recovery_epoch 递增
        now[0] = 61.0
        r3 = await cache.get_or_discover(servers)
        assert not r3.transient_failures
        assert r3.catalog == {"ok": ("ok_tool",), "flaky": ("recovered",)}
        assert (ok_calls, flaky_calls) == (1, 2)
        assert cache.recovery_epoch == 1

        # 恢复后转为永不过期
        now[0] = 100000.0
        r4 = await cache.get_or_discover(servers)
        assert r4.catalog == r3.catalog
        assert (ok_calls, flaky_calls) == (1, 2)

    asyncio.run(run())


def test_invalidate_server_and_background_warmup_and_lru_eviction():
    calls: list[str] = []

    async def discover(servers, allowlists):
        name = next(iter(servers))
        calls.append(name)
        return McpDiscoveryResult(catalog={name: (f"t{len(calls)}",)})

    cache = McpToolCache(max_entries=2, discover=discover)

    async def run():
        # LRU 淘汰
        a = await cache.get_or_discover(_server("https://1.test", name="s1"))
        await cache.get_or_discover(_server("https://2.test", name="s2"))
        assert (await cache.get_or_discover(_server("https://1.test", name="s1"))).catalog == a.catalog
        await cache.get_or_discover(_server("https://3.test", name="s3"))
        assert calls == ["s1", "s2", "s3"]
        # s1 保留，s2 被淘汰
        await cache.get_or_discover(_server("https://1.test", name="s1"))
        assert len(calls) == 3
        await cache.get_or_discover(_server("https://2.test", name="s2"))
        assert calls == ["s1", "s2", "s3", "s2"]

        # 手动失效单个服务：递增 recovery_epoch，不影响另一个服务
        epoch_before = cache.recovery_epoch
        assert cache.invalidate_server("s2") is True
        assert cache.recovery_epoch == epoch_before + 1
        assert cache.invalidate_server("nonexistent") is False
        assert cache.recovery_epoch == epoch_before + 1

        # 后台异步预热
        task = cache.schedule_warmup(_server("https://2.test", name="s2"))
        assert task is not None
        await task
        assert calls == ["s1", "s2", "s3", "s2", "s2"]

        await cache.close()
        await cache.get_or_discover(_server("https://2.test", name="s2"))
        assert len(calls) == 6

    asyncio.run(run())


def test_concurrent_single_flight_and_waiter_cancellation():
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0
    cancelled_inside = False

    async def discover(servers, allowlists):
        nonlocal calls, cancelled_inside
        calls += 1
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled_inside = True
            raise
        return McpDiscoveryResult(catalog={"demo": ("ok",)})

    cache = McpToolCache(discover=discover)

    async def run():
        first = asyncio.create_task(cache.get_or_discover(_server("https://shared.test")))
        await started.wait()
        second = asyncio.create_task(cache.get_or_discover(_server("https://shared.test")))
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert not cancelled_inside
        release.set()
        result = await second
        assert result.catalog == {"demo": ("ok",)}
        assert calls == 1

        started.clear()
        release.clear()
        solo = asyncio.create_task(cache.get_or_discover(_server("https://solo.test")))
        await started.wait()
        solo.cancel()
        with pytest.raises(asyncio.CancelledError):
            await solo
        assert cancelled_inside
        assert cache._pending == {}

    asyncio.run(run())


def test_exception_is_not_cached_and_next_call_retries():
    calls = 0

    async def discover(servers, allowlists):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("unexpected failure")
        return McpDiscoveryResult(catalog={"demo": ("ok",)})

    cache = McpToolCache(discover=discover)

    async def run():
        with pytest.raises(RuntimeError, match="unexpected failure"):
            await cache.get_or_discover(_server())
        assert cache._pending == {}
        assert cache._cache == {}
        result = await cache.get_or_discover(_server())
        assert result.catalog == {"demo": ("ok",)}
        assert calls == 2

    asyncio.run(run())


def test_invalidating_only_inflight_does_not_let_it_replace_newer_result():
    async def run():
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def discover(servers, allowlists):
            calls.append(1)
            if len(calls) == 1:
                entered.set()
                await release.wait()
                return McpDiscoveryResult(catalog={"demo": ("old",)})
            return McpDiscoveryResult(catalog={"demo": ("new",)})

        cache = McpToolCache(discover=discover)
        old = asyncio.create_task(cache.get_or_discover(_server()))
        await entered.wait()
        try:
            assert cache.invalidate_server("demo")
            new = await asyncio.wait_for(cache.get_or_discover(_server()), 2)
            assert new.catalog == {"demo": ("new",)}
            release.set()
            with pytest.raises(RuntimeError, match="失效"):
                await old
            assert await cache.get_or_discover(_server()) is new
            assert len(calls) == 2
        finally:
            release.set()
            await asyncio.gather(old, return_exceptions=True)
            await cache.close()
    asyncio.run(run())
