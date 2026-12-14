"""对未保存的聊天模型进行有界的短文本探测。"""

import asyncio
import json
from urllib.parse import urlsplit

import httpx

from melonclaw.core.knowledge_embedding import EMBEDDING_PROVIDER_KEY
from melonclaw.core.model_catalog import ModelConfigError
from melonclaw.core.reasoning import protocol_options
from melonclaw.repository.accounts import check_current_account

_MAX_RESPONSE_BYTES = 1024 * 1024
_PROBE_LIMIT = asyncio.Semaphore(8)


async def probe_chat_model(provider, api_key: str, model_name: str) -> None:
    """使用保存的供应商配置请求一次；不返回远端正文或异常详情。"""
    base = provider["base_url"].rstrip("/")
    parsed = urlsplit(base)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ModelConfigError("供应商地址无效，请检查配置。")
    headers = dict(provider["request_headers"])
    payload = {"model": model_name, "messages": [{"role": "user", "content": "请回复：OK"}], "max_tokens": 32}
    if provider["provider_type"] == "anthropic":
        endpoint = base + "/v1/messages"
        headers.update({"x-api-key": api_key, "anthropic-version": "2023-06-01"})
    elif provider["provider_type"] == "openai_compatible":
        endpoint = base + "/chat/completions"
        headers["Authorization"] = f"Bearer {api_key}"
        _, extra = protocol_options(provider["extra_config"])
        payload.update(extra)
        payload["temperature"] = 0
    else:
        raise ModelConfigError("不支持此供应商协议。")
    try:
        async with asyncio.timeout(30), _PROBE_LIMIT:
            async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
                async with client.stream("POST", endpoint, headers=headers, json=payload) as response:
                    status = response.status_code
                    if status in {401, 403}:
                        raise ModelConfigError("模型测试失败：认证失败或无模型使用权限，请检查 API Key 和权限。")
                    if status != 200:
                        raise ModelConfigError(f"模型测试失败（HTTP {status}），请检查模型 ID、额度和供应商配置。")
                    chunks, size = [], 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > _MAX_RESPONSE_BYTES:
                            raise ModelConfigError("模型测试失败：响应过大。")
                        chunks.append(chunk)
        result = json.loads(b"".join(chunks))
        if provider["provider_type"] == "anthropic":
            valid = any(isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str) and item["text"].strip() for item in result["content"])
        else:
            content = result["choices"][0]["message"]["content"]
            valid = isinstance(content, str) and bool(content.strip())
        if not valid:
            raise ModelConfigError("模型测试失败：未收到有效文本回复。")
    except ModelConfigError:
        raise
    except (TimeoutError, httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise ModelConfigError("模型测试失败，请检查网络、模型 ID 和供应商配置。") from None


class ProbePermissionError(PermissionError):
    status_code = 403


async def probe_unsaved_model(resources, user_id: str, provider_key: str, scope: str, model_name: str) -> None:
    role = await resources._role(user_id)
    if provider_key == EMBEDDING_PROVIDER_KEY:
        raise ProbePermissionError("内部服务不提供用户配置。")
    if scope == "global":
        if role not in {"admin", "owner"}:
            raise ProbePermissionError("该操作需要管理员权限。")
    elif scope != "user":
        raise ModelConfigError("模型作用域无效。")
    name = model_name.strip()
    if not name or len(name) > 160:
        raise ModelConfigError("请填写有效的模型 ID。")
    provider = await resources.storage.get_provider_row(provider_key)
    if provider is None:
        raise ModelConfigError("供应商不存在。")
    if scope == "global":
        if not provider["enabled"]:
            raise ModelConfigError("所选供应商已停用。")
        key = await resources.storage.effective_provider_api_key(provider, user_id)
    else:
        personal = await resources.storage.get_user_provider_key(provider_key, user_id)
        key = personal["api_key"] if personal else None
    if not key:
        raise ModelConfigError("未配置可用的 API Key。")
    await check_current_account(resources.storage)
    await probe_chat_model(provider, key, name)
