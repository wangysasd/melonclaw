import { authEvents } from "./authLifecycle";
import { authHeader, clearAccessToken, requestHeaders } from "./authHeaders";

/**
 * REST 客户端：统一 baseURL、查询参数、错误归一化。
 *
 * VITE_API_BASE_URL 为空时使用同源请求：开发期由 Vite 代理 /api，
 * 生产期由 Nginx/Node 静态服务反代 /api；仅在前后端不同源部署时需要配置。
 */
export const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL ?? ""
).replace(/\/+$/, "");

/** 后端错误响应统一为 { "error": "<脱敏文案>" }；503 未就绪时可能返回 status 对象。 */
export class ApiError extends Error {
  readonly status: number;
  readonly errorCode?: string;

  constructor(status: number, message: string, errorCode?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.errorCode = errorCode;
  }
}

interface ApiRequestOptions {
  method?: "GET" | "POST" | "PATCH" | "PUT" | "DELETE";
  query?: Record<string, string | number | undefined | null>;
  body?: unknown;
  signal?: AbortSignal;
}

export function responseError(status: number, body: unknown, sentAuthorization?: string): ApiError {
  const record = body && typeof body === "object" ? body as Record<string, unknown> : {};
  const text = record.error ?? record.message ?? record.detail;
  const message = typeof text === "string" && text.trim() ? text : `请求失败（${status}）。`;
  const errorCode = typeof record.error_code === "string" ? record.error_code : undefined;
  notifyUnauthorized(status, sentAuthorization);
  if (status === 409 && message.includes("当前用户已变化") && sentAuthorization === authHeader().Authorization) {
    authEvents.dispatchEvent(new Event("melonclaw-auth-change"));
  }
  return new ApiError(status, message, errorCode);
}

export async function parseErrorResponse(response: Response, sentAuthorization?: string): Promise<ApiError> {
  let body: unknown;
  try { body = await response.json(); } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
  }
  return responseError(response.status, body, sentAuthorization);
}

export function buildQuery(
  query: ApiRequestOptions["query"],
): string {
  if (!query) {
    return "";
  }
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null || value === "") {
      continue;
    }
    params.set(key, String(value));
  }
  const encoded = params.toString();
  return encoded ? `?${encoded}` : "";
}

async function authorizedFetch(url: string, options: RequestInit, headers: Record<string, string>) {
  let response: Response;
  try {
    response = await fetch(url, { ...options, cache: "no-store", headers });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError(0, "无法连接到 MelonClaw 服务，请检查网络或服务状态。");
  }
  if (!response.ok) throw await parseErrorResponse(response, headers.Authorization);
  return response;
}

export async function apiRequest<T>(path: string, options: ApiRequestOptions = {}): Promise<T> {
  const url = `${API_BASE_URL}${path}${buildQuery(options.query)}`;
  const headers = requestHeaders(options.body !== undefined ? { "Content-Type": "application/json" } : {});
  const response = await authorizedFetch(url, {
    method: options.method ?? "GET",
    body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    signal: options.signal,
  }, headers);
  return response.json();
}

export async function fetchAuthorizedBlob(url: string, signal?: AbortSignal): Promise<Blob> {
  const response = await authorizedFetch(url, { signal }, requestHeaders());
  return response.blob();
}

function notifyUnauthorized(status: number, sentAuthorization: string | undefined) {
  if (status !== 401 || sentAuthorization !== authHeader().Authorization) return;
  clearAccessToken();
  authEvents.dispatchEvent(new Event("melonclaw-auth-expired"));
}
