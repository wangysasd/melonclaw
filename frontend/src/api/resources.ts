import { requestHeaders } from "./auth";
import type { ManageableSkill, McpServer, SkillImportDraft, SkillContentPreview, SkillOption } from "../types/api";

import { API_BASE_URL, apiRequest, parseErrorResponse, buildQuery, fetchAuthorizedBlob } from "./http";
import { downloadBlob } from "../lib/resultExport";

export function listSkills(
  input: { userId: string },
  signal?: AbortSignal,
): Promise<{ items: SkillOption[] }> {
  return apiRequest<{ items: SkillOption[] }>("/api/skills", {
    query: { user_id: input.userId },
    signal,
  });
}

export function listManageableSkills(input: {
  userId: string;
}): Promise<{ items: ManageableSkill[] }> {
  return apiRequest<{ items: ManageableSkill[] }>("/api/skills/manage", {
    query: { user_id: input.userId },
  });
}

export async function downloadSkill(
  name: string,
  input: { userId: string; scope: "global" | "user" },
  signal?: AbortSignal,
): Promise<void> {
  const url = `${API_BASE_URL}/api/skills/${encodeURIComponent(name)}/download${buildQuery({ user_id: input.userId, scope: input.scope })}`;
  const blob = await fetchAuthorizedBlob(url, signal);
  downloadBlob(blob, `${name}.zip`);
}

/** POST /api/skills/import/prepare：multipart ZIP 上传，返回待确认草稿。 */
export async function prepareSkillImport(input: {
  userId: string;
  file: File;
  targetId?: string;
}): Promise<SkillImportDraft> {
  const form = new FormData();
  form.append("user_id", input.userId);
  form.append("file", input.file);
  if (input.targetId) form.append("target_id", input.targetId);
  const headers = requestHeaders();
  const response = await fetch(`${API_BASE_URL}/api/skills/import/prepare`, {
    cache: "no-store",
    headers,
    method: "POST",
    body: form,
  });
  if (!response.ok) throw await parseErrorResponse(response, headers.Authorization);
  return (await response.json()) as SkillImportDraft;
}

export function prepareRemoteSkillInstall(input: {
  userId: string;
  repo: string;
  targetId?: string;
}, signal?: AbortSignal): Promise<SkillImportDraft> {
  return apiRequest<SkillImportDraft>("/api/skills/install/remote", {
    method: "POST",
    body: { user_id: input.userId, repo: input.repo, target_id: input.targetId },
    signal,
  });
}

export function confirmSkillImport(input: {
  userId: string;
  draftId: string;
}): Promise<{ ok: boolean }> {
  return apiRequest("/api/skills/import/confirm", {
    method: "POST",
    body: { user_id: input.userId, draft_id: input.draftId },
  });
}

export function cancelSkillImport(input: {
  userId: string;
  draftId: string;
}): Promise<{ ok: boolean }> {
  return apiRequest("/api/skills/import/cancel", {
    method: "POST",
    body: { user_id: input.userId, draft_id: input.draftId },
  });
}

export function updateSkill(
  name: string,
  input: { userId: string; enabled: boolean; scope: "global" | "user" },
): Promise<{ ok: boolean }> {
  return apiRequest(`/api/skills/${encodeURIComponent(name)}`, {
    method: "PATCH",
    body: { user_id: input.userId, enabled: input.enabled, scope: input.scope },
  });
}

/** 全员启停共享 Skill；仅 admin/owner。 */
export function updateSkillGlobalState(
  name: string,
  input: { userId: string; enabled: boolean },
): Promise<{ ok: boolean }> {
  return apiRequest(
    `/api/skills/${encodeURIComponent(name)}/global-state`,
    {
      method: "PATCH",
      body: { user_id: input.userId, enabled: input.enabled },
    },
  );
}

export function deleteSkill(
  name: string,
  input: { userId: string; scope: "global" | "user" },
): Promise<{ ok: boolean }> {
  return apiRequest(`/api/skills/${encodeURIComponent(name)}`, {
    method: "DELETE",
    query: { user_id: input.userId, scope: input.scope },
  });
}

export function skillDetails(name: string, input: { userId: string; scope: "global" | "user" }): Promise<SkillContentPreview> {
  return apiRequest(`/api/skills/${encodeURIComponent(name)}/details`, {
    query: { user_id: input.userId, scope: input.scope },
  });
}

export function recoverSkills(userId: string): Promise<{ summary: string; missing: string[]; orphaned: string[]; registered: string[] }> {
  return apiRequest("/api/skills/recover", { method: "POST", query: { user_id: userId } });
}

export function listMcp(
  input: { userId: string },
  signal?: AbortSignal,
): Promise<{ items: McpServer[] }> {
  return apiRequest<{ items: McpServer[] }>("/api/mcp", {
    query: { user_id: input.userId },
    signal,
  });
}
