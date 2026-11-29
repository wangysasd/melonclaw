"""未保存聊天模型探测的协议、权限与错误边界。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from melonclaw.core.model_catalog import ModelConfigError
from melonclaw.services.model_probe import (
    ProbePermissionError,
    probe_chat_model,
    probe_unsaved_model,
)
from melonclaw.services.resource_service import ResourceService


@pytest.fixture
def anyio_backend():
    return "asyncio"


def provider(kind="openai_compatible"):
    return {"provider_key": "example", "provider_type": kind, "base_url": "https://models.example",
            "enabled": True, "request_headers": {"X-Client": "melon"}, "extra_config": {}}


@pytest.mark.anyio
@pytest.mark.parametrize("kind,path,answer", [
    ("openai_compatible", "/chat/completions", {"choices": [{"message": {"content": "好的"}}]}),
    ("anthropic", "/v1/messages", {"content": [{"type": "text", "text": "OK"}]}),
])
async def test_probe_sends_small_real_chat_request(monkeypatch, kind, path, answer):
    import json

    seen = []
    def respond(request):
        seen.append(request)
        return httpx.Response(200, json=answer)
    original = httpx.AsyncClient
    monkeypatch.setattr("melonclaw.services.model_probe.httpx.AsyncClient", lambda **kw: original(transport=httpx.MockTransport(respond), **kw))
    await probe_chat_model(provider(kind), "example-secret", "model-id")
    request = seen[0]
    body = json.loads(request.content)
    assert request.url.path == path
    assert body["model"] == "model-id" and body["max_tokens"] == 32
    assert body["messages"] == [{"role": "user", "content": "请回复：OK"}]
    assert request.headers["x-client"] == "melon"
    assert (request.headers["x-api-key"] if kind == "anthropic" else request.headers["authorization"]) in {"example-secret", "Bearer example-secret"}


@pytest.mark.anyio
async def test_probe_never_returns_remote_error_body(monkeypatch):
    original = httpx.AsyncClient
    monkeypatch.setattr("melonclaw.services.model_probe.httpx.AsyncClient", lambda **kw: original(transport=httpx.MockTransport(lambda request: httpx.Response(401, text="secret leak")), **kw))
    with pytest.raises(ModelConfigError) as error:
        await probe_chat_model(provider(), "example-secret", "model-id")
    assert "secret" not in str(error.value)


@pytest.mark.anyio
async def test_scope_and_credential_resolution(monkeypatch):
    store = SimpleNamespace(get_user_context=AsyncMock(return_value=SimpleNamespace(tenant_role="member")),
        get_provider_row=AsyncMock(return_value=provider()),
        get_user_provider_key=AsyncMock(return_value={"api_key": "personal"}),
        effective_provider_api_key=AsyncMock(return_value="effective"))
    service = ResourceService(SimpleNamespace(require_ready=lambda: store))
    probe = AsyncMock()
    monkeypatch.setattr("melonclaw.services.model_probe.probe_chat_model", probe)
    with pytest.raises(ProbePermissionError):
        await probe_unsaved_model(service, "user", "example", "global", "model")
    await probe_unsaved_model(service, "user", "example", "user", " model ")
    probe.assert_awaited_once_with(store.get_provider_row.return_value, "personal", "model")
    store.effective_provider_api_key.assert_not_awaited()
    store.get_user_context.return_value.tenant_role = "admin"
    await probe_unsaved_model(service, "admin", "example", "global", "model")
    assert probe.await_args.args[1] == "effective"
