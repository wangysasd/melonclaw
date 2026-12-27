"""针对账户认证和 schema 更新新增边界的回归测试。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
from account_fixtures import use_access_token

from melonclaw.api.app import create_app
from melonclaw.core.passwords import hash_password, verify_password
from melonclaw.repository.models import UserContext


class _MemoryAccounts:
    """只替代数据库读写的认证路由测试存储。"""

    def __init__(self, encoded: str):
        self.encoded = encoded
        self.users = {
            user_id: UserContext(user_id, user_id, "system", "系统")
            for user_id in ("admin", "alice")
        }

    @asynccontextmanager
    async def account_guard(self, **_kwargs):
        yield

    async def get_user_context(self, user_id):
        return self.users.get(user_id)

    async def active_user(self, user_id, *, connection=None):
        return self.users.get(user_id)

    async def account_password(self, user_id, *, connection=None):
        return self.encoded if user_id in self.users else None


@pytest.mark.parametrize(
    "encoded",
    ["scrypt", "scrypt$salt", "scrypt$salt$hash$extra", "scrypt$salt$hash",
     "scrypt$" + "a" * 32 + "$" + "é" * 128],
)
def test_malformed_password_hash_is_a_normal_authentication_failure(encoded):
    """损坏的持久化散列应返回 False，不能让验证函数抛出解析异常。"""

    assert verify_password("valid-password", encoded) is False


def test_cookie_identity_assertions_reject_header_query_and_json_spoofing(monkeypatch):
    monkeypatch.setenv("profile", "")

    async def run():
        app = create_app()
        storage = _MemoryAccounts(hash_password("password-123"))
        app.state.chat = SimpleNamespace(storage=storage)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            login = await client.post(
                "/api/auth/login",
                json={"user_id": "alice", "password": "password-123"},
            )
            assert login.status_code == 200
            use_access_token(client, login)

            assert (
                await client.get(
                    "/api/status", headers={"X-Melonclaw-User": "admin"}
                )
            ).status_code == 409
            assert (
                await client.get("/api/projects?user_id=alice&user_id=admin")
            ).status_code == 409
            assert (
                await client.post(
                    "/api/projects", json={"user_id": "admin", "name": "spoof"}
                )
            ).status_code == 409
            assert (
                await client.post(
                    "/api/projects",
                    json={"user_id": "alice", "actor_user_id": "admin", "name": "spoof"},
                )
            ).status_code == 409
            assert (
                await client.post(
                    "/api/projects",
                    files={"user_id": (None, "admin"), "name": (None, "spoof")},
                )
            ).status_code == 409
            assert (await client.get("/api/auth/session")).json()["user_id"] == "alice"
            assert (
                await client.post(
                    "/api/admin/users",
                    json={
                        "user_id": "bob",
                        "user_name_zh": "用户",
                        "tenant_id": "system",
                        "password": "bob-password",
                        "confirm_password": "bob-password",
                    },
                )
            ).status_code == 403

    asyncio.run(run())


def test_configured_cors_origin_can_submit_login(monkeypatch):
    monkeypatch.setenv("profile", "")
    monkeypatch.setenv("MELONCLAW_ALLOWED_ORIGINS", "http://api.test:8001")

    async def run():
        app = create_app()
        app.state.chat = SimpleNamespace(
            storage=_MemoryAccounts(hash_password("password-123"))
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            response = await client.post(
                "/api/auth/login",
                json={"user_id": "alice", "password": "password-123"},
                headers={"Origin": "http://api.test:8001", "Sec-Fetch-Site": "same-site"},
            )
            assert response.status_code == 200

    asyncio.run(run())


@pytest.mark.parametrize("ready,executor_ready", [(False, False), (False, True), (True, False), (True, True)])
def test_public_readiness_matches_manager_without_exposing_errors(ready, executor_ready):
    async def run():
        app = create_app()
        app.state.chat = SimpleNamespace(ready=ready, storage=None, startup_error="private error")
        app.state.task_scheduler = SimpleNamespace(status=lambda: {"ready": executor_ready})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/ready")
            assert response.status_code == (200 if ready and executor_ready else 503)
            assert response.json() == {"ready": ready and executor_ready}
            assert response.headers["cache-control"] == "no-store"
            assert (await client.get("/api/auth/config")).status_code == 200
    asyncio.run(run())


@pytest.mark.parametrize("origin,site,status", [
    ("http://api.test", "same-origin", 200),
    ("http://api.test:8001", "same-site", 200),
    ("http://api.test:8002", "same-site", 403),
    ("http://frontend.test", "cross-site", 403),
    ("null", "same-site", 403),
])
def test_login_origin_boundary_and_cors_preflight(monkeypatch, origin, site, status):
    monkeypatch.setenv("profile", "")
    monkeypatch.setenv("MELONCLAW_ALLOWED_ORIGINS", "http://api.test:8001,http://frontend.test")
    async def run():
        app = create_app()
        app.state.chat = SimpleNamespace(storage=_MemoryAccounts(hash_password("password-123")))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api.test") as client:
            preflight = await client.options("/api/auth/login", headers={
                "Origin": "http://api.test:8001", "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type,x-melonclaw-user",
            })
            assert preflight.status_code == 200
            assert preflight.headers["access-control-allow-origin"] == "http://api.test:8001"
            assert preflight.headers["access-control-allow-credentials"] == "true"
            allowed = preflight.headers["access-control-allow-headers"].lower()
            assert "authorization" in allowed
            assert "content-type" in allowed
            assert "x-melonclaw-user" in allowed
            response = await client.post("/api/auth/login", json={
                "user_id": "alice", "password": "password-123",
            }, headers={"Origin": origin, "Sec-Fetch-Site": site})
            assert response.status_code == status
            if status == 200:
                assert (await client.get(
                    "/api/auth/session",
                    headers={"Authorization": f"Bearer {response.json()['access_token']}"},
                )).status_code == 200
    asyncio.run(run())


def test_corrupt_stored_password_returns_uniform_login_failure():
    async def run():
        app = create_app()
        app.state.chat = SimpleNamespace(storage=_MemoryAccounts("scrypt$broken"))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/auth/login", json={"user_id": "alice", "password": "valid-password"})
            assert response.status_code == 401
            assert response.json() == {"detail": "用户 ID 或密码错误。"}
            cookie = response.headers.get("set-cookie", "")
            assert cookie.startswith("melonclaw_device=")
            assert "access_token" not in cookie
    asyncio.run(run())
