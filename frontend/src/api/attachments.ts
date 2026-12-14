import { requestHeaders } from "./auth";
import type { AttachmentCapabilities, AttachmentSummary } from "../types/api";

import { API_BASE_URL, ApiError, apiRequest, responseError } from "./http";

export interface UploadedAttachment extends AttachmentSummary {
  derived_size_bytes?: number;
}

type AttachmentAccessInput = {
  userId: string;
  projectId?: string | null;
  conversationId?: string | null;
};

function attachmentAccessQuery(input: AttachmentAccessInput) {
  return {
    user_id: input.userId,
    project_id: input.projectId,
    conversation_id: input.conversationId,
  };
}

/** GET /api/attachments/capabilities：类型与限制的单一来源。 */
export function getAttachmentCapabilities(
  signal?: AbortSignal,
): Promise<AttachmentCapabilities> {
  return apiRequest<AttachmentCapabilities>("/api/attachments/capabilities", {
    signal,
  });
}

function abortError(): DOMException {
  return new DOMException("请求已取消。", "AbortError");
}

function parseXhrError(request: XMLHttpRequest, sentAuthorization?: string): ApiError {
  let body: unknown;
  try { body = JSON.parse(request.responseText); } catch { /* 非 JSON 使用通用提示 */ }
  return responseError(request.status, body, sentAuthorization);
}

/**
 * 上传附件。使用 XMLHttpRequest 而不是 fetch，因为只有 XHR 能上报
 * 上传进度（fetch 至今没有上传方向的进度事件）。
 */
export function uploadAttachment(
  target: { projectId: string } | { conversationId: string },
  input: {
    userId: string;
    file: File;
    clientRequestId: string;
    modelId?: string;
    onProgress?: (percent: number) => void;
  },
  signal?: AbortSignal,
): Promise<UploadedAttachment> {
  const form = new FormData();
  form.append("file", input.file);
  form.append("user_id", input.userId);
  form.append("client_request_id", input.clientRequestId);
  if (input.modelId) form.append("model_id", input.modelId);
  const url = "projectId" in target
    ? `${API_BASE_URL}/api/projects/${encodeURIComponent(target.projectId)}/attachments`
    : `${API_BASE_URL}/api/conversations/${encodeURIComponent(target.conversationId)}/attachments`;
  return new Promise<UploadedAttachment>((resolve, reject) => {
    if (signal?.aborted) {
      reject(abortError());
      return;
    }
    const request = new XMLHttpRequest();
    request.open("POST", url);
    const headers = requestHeaders();
    for (const [key, value] of Object.entries(headers)) request.setRequestHeader(key, value);
    const handleAbort = () => request.abort();
    signal?.addEventListener("abort", handleAbort, { once: true });
    const detach = () => signal?.removeEventListener("abort", handleAbort);
    request.upload.onprogress = (event) => {
      if (!input.onProgress || !event.lengthComputable || event.total <= 0) return;
      input.onProgress(
        Math.min(100, Math.max(0, Math.floor((event.loaded / event.total) * 100))),
      );
    };
    request.onload = () => {
      detach();
      if (request.status >= 200 && request.status < 300) {
        try {
          resolve(JSON.parse(request.responseText) as UploadedAttachment);
        } catch {
          reject(new ApiError(request.status, "附件上传响应无法解析。"));
        }
        return;
      }
      reject(parseXhrError(request, headers.Authorization));
    };
    request.onerror = () => {
      detach();
      reject(new ApiError(0, "无法连接到 MelonClaw 服务，请检查网络或服务状态。"));
    };
    request.onabort = () => {
      detach();
      reject(abortError());
    };
    request.send(form);
  });
}

/** 同步识别 OCR 附件，或重新排队本地解析。 */
export function retryAttachmentParse(
  attachmentId: string,
  input: AttachmentAccessInput & { modelId?: string },
  signal?: AbortSignal,
): Promise<UploadedAttachment> {
  return apiRequest<UploadedAttachment>(
    `/api/attachments/${encodeURIComponent(attachmentId)}/parse`,
    {
      method: "POST",
      query: { ...attachmentAccessQuery(input), model_id: input.modelId },
      signal,
    },
  );
}

export function getAttachment(
  attachmentId: string,
  input: AttachmentAccessInput,
  signal?: AbortSignal,
): Promise<UploadedAttachment> {
  return apiRequest<UploadedAttachment>(
    `/api/attachments/${encodeURIComponent(attachmentId)}`,
    { query: attachmentAccessQuery(input), signal },
  );
}

export function deleteAttachment(
  attachmentId: string,
  input: AttachmentAccessInput,
): Promise<UploadedAttachment> {
  return apiRequest<UploadedAttachment>(
    `/api/attachments/${encodeURIComponent(attachmentId)}`,
    {
      method: "DELETE",
      query: attachmentAccessQuery(input),
    },
  );
}

export function attachmentContentUrl(
  attachmentId: string,
  input: AttachmentAccessInput,
  preview = false,
): string {
  const params = new URLSearchParams({ user_id: input.userId });
  if (input.projectId) params.set("project_id", input.projectId);
  if (input.conversationId) params.set("conversation_id", input.conversationId);
  if (preview) params.set("preview", "true");
  return `${API_BASE_URL}/api/attachments/${encodeURIComponent(attachmentId)}/content?${params.toString()}`;
}
