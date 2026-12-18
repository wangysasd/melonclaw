import type { ManageableModel, ManageableProvider, ModelCatalog } from "../types/api";

import { apiRequest } from "./http";

export function listModels(
  input: { userId: string },
  signal?: AbortSignal,
): Promise<ModelCatalog> {
  return apiRequest<ModelCatalog>("/api/models", {
    query: { user_id: input.userId },
    signal,
  });
}

export function listManageableModels(
  input: { userId: string; purpose?: "chat" },
  signal?: AbortSignal,
): Promise<{ items: ManageableModel[] }> {
  return apiRequest<{ items: ManageableModel[] }>("/api/models/manage", {
    query: { user_id: input.userId, purpose: input.purpose },
    signal,
  });
}

export function createModel(input: {
  userId: string;
  providerKey: string;
  scope: "global" | "user";
  displayName: string;
  modelName: string;
  contextWindow?: number | null;
  supportsImageInput?: boolean;
  purpose?: "chat";
  enabled?: boolean;
}): Promise<{ ok: boolean }> {
  return apiRequest("/api/models", {
    method: "POST",
    body: {
      user_id: input.userId,
      provider_key: input.providerKey,
      scope: input.scope,
      display_name: input.displayName,
      model_name: input.modelName,
      context_window: input.contextWindow,
      purpose: input.purpose,
      supports_image_input: input.supportsImageInput,
      enabled: input.enabled ?? true,
    },
  });
}

export function updateModel(
  modelKey: string,
  input: {
    userId: string;
    enabled?: boolean;
    displayName?: string;
    modelName?: string;
    contextWindow?: number;
    supportsImageInput?: boolean;
    /** 设为平台默认模型（仅管理员、global scope）。 */
    isDefault?: boolean;
  },
): Promise<{ ok: boolean }> {
  return apiRequest(`/api/models/${encodeURIComponent(modelKey)}`, {
    method: "PATCH",
    body: {
      user_id: input.userId,
      enabled: input.enabled,
      display_name: input.displayName,
      model_name: input.modelName,
      context_window: input.contextWindow,
      is_default: input.isDefault,
      supports_image_input: input.supportsImageInput,
    },
  });
}

export function deleteModel(
  modelKey: string,
  input: { userId: string },
): Promise<{ ok: boolean }> {
  return apiRequest(`/api/models/${encodeURIComponent(modelKey)}`, {
    method: "DELETE",
    query: { user_id: input.userId },
  });
}

export function listManageableProviders(
  input: { userId: string },
  signal?: AbortSignal,
): Promise<{ items: ManageableProvider[] }> {
  return apiRequest<{ items: ManageableProvider[] }>("/api/model-providers", {
    query: { user_id: input.userId },
    signal,
  });
}

export function createProvider(input: {
  userId: string;
  providerKey: string;
  scope: "global";
  displayName: string;
  providerType?: string;
  baseUrl: string;
  apiKey?: string | null;
  modelsEndpoint?: string | null;
  apiKeyEnv?: string;
  requestHeaders?: Record<string, string>;
  extraConfig?: Record<string, unknown>;
  enabled?: boolean;
}): Promise<{ ok: boolean }> {
  return apiRequest("/api/model-providers", {
    method: "POST",
    body: {
      user_id: input.userId,
      provider_key: input.providerKey,
      scope: input.scope,
      display_name: input.displayName,
      provider_type: input.providerType ?? "openai_compatible",
      base_url: input.baseUrl,
      api_key: input.apiKey ?? null,
      models_endpoint: input.modelsEndpoint ?? null,
      api_key_env: input.apiKeyEnv,
      request_headers: input.requestHeaders,
      extra_config: input.extraConfig,
      enabled: input.enabled ?? true,
    },
  });
}

export function updateProvider(
  providerKey: string,
  input: {
    userId: string;
    enabled?: boolean;
    displayName?: string;
    providerType?: "openai_compatible" | "anthropic";
    baseUrl?: string;
    apiKey?: string | null;
    modelsEndpoint?: string | null;
    apiKeyEnv?: string;
    requestHeaders?: Record<string, string>;
    extraConfig?: Record<string, unknown>;
  },
): Promise<{ ok: boolean }> {
  return apiRequest(
    `/api/model-providers/${encodeURIComponent(providerKey)}`,
    {
      method: "PATCH",
      body: {
        user_id: input.userId,
        enabled: input.enabled,
        display_name: input.displayName,
        provider_type: input.providerType,
        base_url: input.baseUrl,
        api_key: input.apiKey ?? null,
        models_endpoint: input.modelsEndpoint ?? null,
        api_key_env: input.apiKeyEnv,
        request_headers: input.requestHeaders,
        extra_config: input.extraConfig,
      },
    },
  );
}

export function deleteProvider(
  providerKey: string,
  input: { userId: string },
): Promise<{ ok: boolean }> {
  return apiRequest(
    `/api/model-providers/${encodeURIComponent(providerKey)}`,
    {
      method: "DELETE",
      query: { user_id: input.userId },
    },
  );
}

/** 实时拉取供应商远端 /models 清单，不落库。 */
export function fetchRemoteModels(
  providerKey: string,
  input: { userId: string; purpose?: "chat"; signal?: AbortSignal },
): Promise<{ items: { id: string; display_name: string }[] }> {
  return apiRequest<{ items: { id: string; display_name: string }[] }>(
    `/api/model-providers/${encodeURIComponent(providerKey)}/remote-models`,
    { query: { user_id: input.userId, purpose: input.purpose }, signal: input.signal },
  );
}

/** 临时测试当前供应商表单的远端 /models 端点，不保存配置或凭据。 */
export function testProviderConnection(input: {
  userId: string;
  providerKey?: string;
  providerType: "openai_compatible" | "anthropic";
  baseUrl: string;
  modelsEndpoint: string;
  apiKey?: string;
  apiKeyEnv: string;
  requestHeaders?: Record<string, string>;
}): Promise<{ model_count: number }> {
  return apiRequest<{ model_count: number }>("/api/model-providers/test-connection", {
    method: "POST",
    body: {
      user_id: input.userId,
      provider_key: input.providerKey,
      provider_type: input.providerType,
      base_url: input.baseUrl,
      models_endpoint: input.modelsEndpoint,
      api_key: input.apiKey,
      api_key_env: input.apiKeyEnv,
      request_headers: input.requestHeaders,
    },
  });
}

/** 普通用户在共享供应商上设置自己的 Key；只写不回读。 */
export function setMyProviderKey(
  providerKey: string,
  input: { userId: string; apiKey: string },
): Promise<{ ok: boolean }> {
  return apiRequest(
    `/api/model-providers/${encodeURIComponent(providerKey)}/my-key`,
    {
      method: "PUT",
      body: { user_id: input.userId, api_key: input.apiKey },
    },
  );
}

/** 清除自己的 Key 覆盖，回落到共享 Key。 */
export function deleteMyProviderKey(
  providerKey: string,
  input: { userId: string },
): Promise<{ ok: boolean }> {
  return apiRequest(
    `/api/model-providers/${encodeURIComponent(providerKey)}/my-key`,
    {
      method: "DELETE",
      query: { user_id: input.userId },
    },
  );
}
