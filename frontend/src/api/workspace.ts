import type {
  ConversationHistory,
  ConversationSummary,
  CreateConversationInput,
  CreateProjectInput,
  DevUser,
  ListConversationsInput,
  ListMessagesInput,
  Project,
  ServiceStatus,
} from "../types/api";

import { apiRequest } from "./http";

export function getStatus(signal?: AbortSignal): Promise<ServiceStatus> {
  return apiRequest<ServiceStatus>("/api/status", { signal });
}

/** 仅供会话允许切换身份时加载开发目录。 */
export function listDevUsers(
  signal?: AbortSignal,
): Promise<{ items: DevUser[] }> {
  return apiRequest<{ items: DevUser[] }>("/api/dev/users", { signal });
}

export function listProjects(
  input: { userId: string },
  signal?: AbortSignal,
): Promise<{ items: Project[] }> {
  return apiRequest<{ items: Project[] }>("/api/projects", {
    query: { user_id: input.userId },
    signal,
  });
}

export function createProject(input: CreateProjectInput): Promise<Project> {
  return apiRequest<Project>("/api/projects", {
    method: "POST",
    body: {
      user_id: input.userId,
      name: input.name,
    },
  });
}

type ResourceIdentity = { userId: string };

export function updateProject(id: string, input: ResourceIdentity & { name?: string; isPinned?: boolean }): Promise<Project> {
  return apiRequest<Project>(`/api/projects/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body: { user_id: input.userId, name: input.name, is_pinned: input.isPinned },
  });
}

export function deleteProject(id: string, input: ResourceIdentity): Promise<{ deleted: boolean }> {
  return apiRequest(`/api/projects/${encodeURIComponent(id)}`, {
    method: "DELETE", query: { user_id: input.userId },
  });
}

export function listConversations(
  input: ListConversationsInput,
  signal?: AbortSignal,
): Promise<{ items: ConversationSummary[]; next_cursor: string | null }> {
  return apiRequest<{
    items: ConversationSummary[];
    next_cursor: string | null;
  }>("/api/conversations", {
    query: {
      user_id: input.userId,
      project_id: input.projectId,
      scope: input.scope,
      task_only: input.taskOnly ? "true" : undefined,
      limit: input.limit ?? 10,
      cursor: input.cursor,
    },
    signal,
  });
}

export function createConversation(
  input: CreateConversationInput,
): Promise<ConversationSummary> {
  return apiRequest<ConversationSummary>("/api/conversations", {
    method: "POST",
    body: {
      user_id: input.userId,
      project_id: input.projectId,
    },
  });
}

export function updateConversation(id: string, input: ResourceIdentity & { name?: string; isPinned?: boolean }): Promise<ConversationSummary> {
  return apiRequest<ConversationSummary>(`/api/conversations/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body: { user_id: input.userId, name: input.name, is_pinned: input.isPinned },
  });
}

export function moveConversationToProject(
  id: string,
  input: ResourceIdentity & { projectId: string },
): Promise<ConversationSummary> {
  return apiRequest<ConversationSummary>(`/api/conversations/${encodeURIComponent(id)}/move-to-project`, {
    method: "POST",
    body: { user_id: input.userId, project_id: input.projectId },
  });
}

export function deleteConversation(id: string, input: ResourceIdentity): Promise<{ deleted: boolean }> {
  return apiRequest(`/api/conversations/${encodeURIComponent(id)}`, {
    method: "DELETE", query: { user_id: input.userId },
  });
}

export function getConversationHistory(
  input: ListMessagesInput,
  signal?: AbortSignal,
): Promise<ConversationHistory> {
  return apiRequest<ConversationHistory>(
    `/api/conversations/${encodeURIComponent(input.conversationId)}/messages`,
    {
      query: {
        user_id: input.userId,
        limit: input.limit ?? 50,
        before_seq: input.beforeSeq,
      },
      signal,
    },
  );
}
