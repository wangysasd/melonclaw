import { createSessionStore, type Scope, type Slice } from "./sessionStore";
import { useSessionAccount } from "./useSessionAccount";
import { switchUser, type AuthUser } from "../api/auth";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useSyncExternalStore,
  useRef,
  type ReactNode,
} from "react";
import { App as AntdApp } from "antd";

import {
  createConversation as apiCreateConversation,
  createProject as apiCreateProject,
  updateProject as apiUpdateProject,
  deleteProject as apiDeleteProject,
  updateConversation as apiUpdateConversation,
  moveConversationToProject as apiMoveConversationToProject,
  deleteConversation as apiDeleteConversation,
  getStatus,
  listSkills,
  listModels,
  listConversations,
  listProjects,
} from "../api/client";
import type { ConversationSummary, Project } from "../types/api";
import {
  type RunStatus,
  type SessionState,
} from "./sessionState";
import {
  conversationStorageKey,
  projectStorageKey,
  readStorage,
  writeStorage,
} from "./storage";

export type { RunStatus, SessionState };

type Commands = Omit<SessionContextValue, keyof SessionState>;
type Context = Commands & { store: ReturnType<typeof createSessionStore> };
const SessionContext = createContext<Context | null>(null);

export interface SessionContextValue extends SessionState, ReturnType<typeof useSessionAccount> {
  smsLogin: boolean;
  getCurrentContext: () => Pick<SessionState, "conversationId" | "draftConversationId" | "projectId" | "userId" | "epoch">;
  changeUser: (userId: string) => Promise<void>;
  openProject: (projectId: string) => Promise<void>;
  openProjectConversation: (projectId: string, conversationId: string) => void;
  openRecent: (conversationId: string) => void;
  closeProject: () => void;
  createProject: (name: string, options?: { openAfterCreate?: boolean }) => Promise<Project | null>;
  updateProject: (id: string, changes: { name?: string; isPinned?: boolean }) => Promise<boolean>;
  deleteProject: (id: string) => Promise<boolean>;
  updateConversation: (id: string, changes: { name?: string; isPinned?: boolean }) => Promise<boolean>;
  moveConversationToProject: (id: string, projectId: string) => Promise<boolean>;
  deleteConversation: (id: string) => Promise<boolean>;
  selectConversation: (conversationId: string) => void;
  loadMoreConversations: () => Promise<void>;
  loadMoreRecents: () => Promise<void>;
  refreshConversations: () => Promise<void>;
  refreshTaskConversations: (signal: AbortSignal) => Promise<void>;
  /** 重新加载 Skill 目录（上传/删除/发布后刷新 Picker）。 */
  refreshSkills: () => Promise<void>;
  /** 重新加载模型目录（自定义模型增删改后刷新选择器）。 */
  refreshModels: () => Promise<void>;
  selectModel: (modelId: string) => void;
  startNewConversation: (projectId?: string | null) => void;
  ensureConversation: () => Promise<ConversationSummary | null>;
  markConversationSubmitted: (conversationId: string, projectId: string, content: string, localOnly?: boolean) => void;
  identifyConversationSubmission: (localId: string, conversationId: string) => void;
  cancelConversationSubmission: (conversationId: string) => void;
  acknowledgeConversationRows: (conversationIds: string[]) => void;
  markConversationStarted: (conversationId: string, projectId: string) => void;
  setBusy: (busy: boolean) => void;
  setRunStatus: (runStatus: RunStatus | null) => void;
  /**
   * 聊天流注册当前 AbortController；切换用户/项目时中止，切换会话时保持连接。
   *
   * 多会话可并发：按 conversationId 分开持有，切会话只保留不断开。
   */
  attachStream: (controller: AbortController | null, conversationId?: string | null) => void;
  /** 标记某会话开始 AI 输出（左栏转圈 + 全局 busy 置位）。 */
  markConversationRunning: (conversationId: string) => void;
  /** 标记某会话输出结束（只清该会话，不影响其他并发会话）。 */
  markConversationIdle: (conversationId: string) => void;
}

export function SessionProvider({ children, initialUser, smsLogin }: {
  children: ReactNode; initialUser: AuthUser; smsLogin: boolean;
}) {
  const { account, users, refreshUsers } = useSessionAccount(initialUser);
  const { message } = AntdApp.useApp();
  const store = useMemo(() => createSessionStore(initialUser.user_id), [initialUser.user_id]);
  const { dispatch, stateRef } = store;
  const generationRef = useRef(0);
  const dataControllerRef = useRef<AbortController | null>(null);
  const streamControllersRef = useRef(new Map<string, AbortController>());
  /** 首次发送与附件入口同时请求时共用一次创建。 */
  const creationPromiseRef = useRef<Promise<ConversationSummary | null> | null>(null);

  const getCurrentContext = useCallback(() => {
    const { conversationId, draftConversationId, projectId, userId, epoch } = stateRef.current;
    return { conversationId, draftConversationId, projectId, userId, epoch };
  }, [stateRef]);

  const bumpGeneration = useCallback(() => {
    generationRef.current += 1;
    dispatch({ type: "epoch" });
    return generationRef.current;
  }, [dispatch]);

  const contextMatches = useCallback(
    (generation: number, ctx: {
      userId?: string;
      projectId?: string;
      conversationId?: string | null;
    }): boolean => {
      const current = stateRef.current;
      if (generation !== generationRef.current) return false;
      if (ctx.userId !== undefined && ctx.userId !== current.userId) return false;
      if (ctx.projectId !== undefined && ctx.projectId !== current.projectId) return false;
      if (
        ctx.conversationId !== undefined &&
        ctx.conversationId !== current.conversationId
      ) {
        return false;
      }
      return true;
    },
    [stateRef],
  );

  const markConversationRunning = useCallback((conversationId: string) => {
    if (!conversationId) return;
    dispatch({ type: "runStarted", conversationId });
    dispatch({ type: "busy", busy: true });
  }, [dispatch]);

  const markConversationIdle = useCallback((conversationId: string) => {
    if (!conversationId) return;
    dispatch({ type: "runFinished", conversationId });
    const remaining = stateRef.current.runningConversationIds.filter(
      (id) => id !== conversationId,
    );
    if (remaining.length === 0) {
      dispatch({ type: "busy", busy: false });
      dispatch({ type: "runStatus", runStatus: null });
    }
  }, [stateRef, dispatch]);

  const abortActiveDataRequests = useCallback(() => {
    dataControllerRef.current?.abort();
    dataControllerRef.current = null;
  }, []);

  /** 选中会话：历史消息由聊天视图在 conversationId 变化时加载。 */
  const selectConversationInternal = useCallback((conversationId: string) => {
    if (!conversationId || conversationId === stateRef.current.conversationId) return;
    abortActiveDataRequests();
    bumpGeneration();
    const { userId } = stateRef.current;
    writeStorage(conversationStorageKey(userId), conversationId);
    dispatch({ type: "conversationSelected", conversationId });
  }, [stateRef, abortActiveDataRequests, bumpGeneration, dispatch]);

  /** 加载会话列表；autoSelect 时恢复记忆会话或选第一项（仅 bootstrap 路径）。 */
  const loadConversationsInternal = useCallback(
    async (options: {
      append?: boolean;
      refreshOnly?: boolean;
      autoSelect?: boolean;
    }) => {
      const { append = false, refreshOnly = false, autoSelect = false } = options;
      const snapshot = stateRef.current;
      const generation = generationRef.current;
      const { userId, projectId } = snapshot;
      const cursor = append ? snapshot.conversationCursor : null;
      dataControllerRef.current?.abort();
      const controller = new AbortController();
      dataControllerRef.current = controller;
      if (projectId && !append) dispatch({ type: "conversationsLoading" });
      try {
        const data = await listConversations(
          {
            userId,
            projectId: projectId || null,
            scope: projectId ? undefined : "unassigned",
            limit: 10,
            cursor,
          },
          controller.signal,
        );
        if (
          !contextMatches(generation, { userId, projectId })
        ) {
          return;
        }
        dispatch({
          type: "conversationsLoaded",
          append,
          items: data.items,
          cursor: data.next_cursor,
          projectId,
        });
        if (autoSelect && !append && !refreshOnly) {
          const saved = readStorage(conversationStorageKey(userId));
          const target =
            data.items.find((item) => item.id === saved) ?? data.items[0];
          if (target) {
            selectConversationInternal(target.id);
          } else {
            dispatch({ type: "conversationSelected", conversationId: null });
          }
        }
      } catch (error) {
        if (error instanceof DOMException && error.name === "AbortError") {
          return;
        }
        if (contextMatches(generation, { userId, projectId })) {
          dispatch({ type: "conversationsLoadFailed" });
          message.error(error instanceof Error ? error.message : String(error));
        }
      } finally {
        if (dataControllerRef.current === controller) {
          dataControllerRef.current = null;
        }
      }
    },
    [stateRef, contextMatches, dispatch, message, selectConversationInternal],
  );

  const loadProjectsInternal = useCallback(async () => {
    const generation = generationRef.current;
    const { userId } = stateRef.current;
    try {
      const data = await listProjects({ userId });
      if (!contextMatches(generation, { userId })) return;
      const saved = readStorage(projectStorageKey(userId)) ?? "";
      // 记忆项目失效时不做 is_default 回退，留空由发消息兜底。
      const projectId = data.items.some((project) => project.id === saved)
        ? saved
        : "";
      writeStorage(projectStorageKey(userId), projectId);
      dispatch({
        type: "bootstrapProjects",
        projects: data.items,
        projectId,
      });
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") return;
      throw error;
    }
  }, [stateRef, contextMatches, dispatch]);

  const loadRecentsInternal = useCallback(
    async (append = false) => {
      const generation = generationRef.current;
      const { userId } = stateRef.current;
      const cursor = append ? stateRef.current.recentsCursor : null;
      try {
        const data = await listConversations({
          userId,
          scope: "unassigned",
          limit: 10,
          cursor,
        });
        if (!contextMatches(generation, { userId })) return;
        dispatch({
          type: "recentsLoaded",
          append,
          items: data.items,
          cursor: data.next_cursor,
        });
      } catch (error) {
        if (error instanceof DOMException && error.name === "AbortError") return;
        if (contextMatches(generation, { userId })) {
          message.error(error instanceof Error ? error.message : String(error));
        }
      }
    },
    [stateRef, contextMatches, dispatch, message],
  );

  const loadModelsInternal = useCallback(async () => {
    const generation = generationRef.current;
    const { userId } = stateRef.current;
    try {
      const data = await listModels({ userId });
      if (!contextMatches(generation, { userId })) return;
      const availableItems = data.items.filter((item) => item.available);
      const selectedModelId = availableItems.find(
        (item) => item.id === data.default_model_id,
      )?.id || availableItems[0]?.id || "";
      dispatch({
        type: "modelsLoaded",
        items: data.items,
        selectedModelId,
      });
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") return;
      if (contextMatches(generation, { userId })) {
        message.error(error instanceof Error ? error.message : String(error));
      }
    }
  }, [stateRef, contextMatches, dispatch, message]);

  const loadSkillsInternal = useCallback(async () => {
    const userId = stateRef.current.userId;
    const generation = generationRef.current;
    dispatch({ type: "skillsLoading", loading: true });
    try {
      const data = await listSkills({ userId });
      if (!contextMatches(generation, { userId })) return;
      dispatch({ type: "skillsLoaded", items: data.items });
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") return;
      if (!contextMatches(generation, { userId })) return;
      dispatch({
        type: "skillsFailed",
        error: error instanceof Error ? error.message : String(error),
      });
    }
  }, [stateRef, contextMatches, dispatch]);

  const changeUser = useCallback(
    async (userId: string) => {
      try {
        await switchUser(userId);
      } catch (error) {
        message.error(error instanceof Error ? error.message : String(error));
      }
    },
    [message],
  );

  const openProject = useCallback(
    async (projectId: string) => {
      const snapshot = stateRef.current;
      if (!snapshot.projects.some((project) => project.id === projectId)) {
        return;
      }
      if (snapshot.projectId === projectId) {
      // 再次点击当前项目 = 关闭项目。
        abortActiveDataRequests();
        bumpGeneration();
        writeStorage(projectStorageKey(snapshot.userId), "");
        dispatch({ type: "contextCleared" });
        await loadConversationsInternal({ append: false, refreshOnly: false });
        return;
      }
      abortActiveDataRequests();
      bumpGeneration();
      writeStorage(projectStorageKey(snapshot.userId), projectId);
      dispatch({ type: "projectSelected", projectId });
      dispatch({ type: "conversationSelected", conversationId: null });
      await loadConversationsInternal({ append: false, refreshOnly: false });
    },
    [stateRef, abortActiveDataRequests, bumpGeneration, dispatch, loadConversationsInternal],
  );

  const openProjectConversation = useCallback((projectId: string, conversationId: string) => {
    const snapshot = stateRef.current;
    if (!snapshot.projects.some((project) => project.id === projectId)) return;
    if (snapshot.projectId === projectId) {
      selectConversationInternal(conversationId);
      return;
    }
    abortActiveDataRequests();
    bumpGeneration();
    writeStorage(projectStorageKey(snapshot.userId), projectId);
    writeStorage(conversationStorageKey(snapshot.userId), conversationId);
    dispatch({ type: "projectConversationSelected", projectId, conversationId });
    void loadConversationsInternal({ refreshOnly: true });
  }, [stateRef, abortActiveDataRequests, bumpGeneration, dispatch, loadConversationsInternal, selectConversationInternal]);

  const closeProject = useCallback(() => {
    const { userId } = stateRef.current;
    abortActiveDataRequests();
    bumpGeneration();
    writeStorage(projectStorageKey(userId), "");
    dispatch({ type: "contextCleared" });
    void loadConversationsInternal({ append: false, refreshOnly: false });
  }, [stateRef, abortActiveDataRequests, bumpGeneration, dispatch, loadConversationsInternal]);

  const openRecent = useCallback(
    (conversationId: string) => {
      const { userId } = stateRef.current;
      abortActiveDataRequests();
      bumpGeneration();
      writeStorage(projectStorageKey(userId), "");
      writeStorage(conversationStorageKey(userId), conversationId);
      dispatch({ type: "recentSelected", conversationId });
    },
    [stateRef, abortActiveDataRequests, bumpGeneration, dispatch],
  );

  /** 新建项目：创建成功后刷新列表并打开新项目。 */
  const createProject = useCallback(
    async (name: string, options?: { openAfterCreate?: boolean }): Promise<Project | null> => {
      const snapshot = stateRef.current;
      if (snapshot.status?.status !== "ready" || !snapshot.contextReady) {
        message.error("服务仍在准备中，请稍候再试。");
        return null;
      }
      const cleanName = name.trim();
      if (!cleanName) {
        message.error("项目名称不能为空。");
        return null;
      }
      const generation = generationRef.current;
      const { userId } = snapshot;
      try {
        const project = await apiCreateProject({
          userId,
          name: cleanName,
        });
        if (!contextMatches(generation, { userId })) return null;
        await loadProjectsInternal();
        if (!contextMatches(generation, { userId })) return null;
        if (options?.openAfterCreate !== false) await openProject(project.id);
        return project;
      } catch (error) {
        if (error instanceof DOMException && error.name === "AbortError") {
          return null;
        }
        message.error(error instanceof Error ? error.message : String(error));
        return null;
      }
    },
    [stateRef, contextMatches, loadProjectsInternal, message, openProject],
  );

  const updateProject = useCallback(async (id: string, changes: { name?: string; isPinned?: boolean }) => {
    const { userId } = stateRef.current;
    try {
      await apiUpdateProject(id, { userId, ...changes });
      await loadProjectsInternal();
      return true;
    } catch (error) {
      message.error(error instanceof Error ? error.message : String(error));
      return false;
    }
  }, [stateRef, loadProjectsInternal, message]);

  const deleteProject = useCallback(async (id: string) => {
    const { userId, projectId } = stateRef.current;
    try {
      await apiDeleteProject(id, { userId });
      if (projectId === id) {
        abortActiveDataRequests();
        bumpGeneration();
        writeStorage(projectStorageKey(userId), "");
        writeStorage(conversationStorageKey(userId), "");
        dispatch({ type: "contextCleared" });
      }
      await loadProjectsInternal();
      if (projectId === id) await loadConversationsInternal({ refreshOnly: true });
      return true;
    } catch (error) {
      message.error(error instanceof Error ? error.message : String(error));
      return false;
    }
  }, [stateRef, abortActiveDataRequests, bumpGeneration, dispatch, loadConversationsInternal, loadProjectsInternal, message]);

  const updateConversation = useCallback(async (id: string, changes: { name?: string; isPinned?: boolean }) => {
    const { userId } = stateRef.current;
    try {
      await apiUpdateConversation(id, { userId, ...changes });
      await Promise.all([
        loadConversationsInternal({ refreshOnly: true }),
        loadRecentsInternal(),
      ]);
      return true;
    } catch (error) {
      message.error(error instanceof Error ? error.message : String(error));
      return false;
    }
  }, [stateRef, loadConversationsInternal, loadRecentsInternal, message]);

  const moveConversationToProject = useCallback(async (id: string, projectId: string) => {
    const snapshot = stateRef.current;
    if (!snapshot.projects.some((project) => project.id === projectId)) return false;
    const { userId } = snapshot;
    try {
      await apiMoveConversationToProject(id, { userId, projectId });
      const current = stateRef.current;
      if (current.userId !== userId) return true;
      dispatch({ type: "conversationMoved" });
      if (current.conversationId === id && !current.projectId) openProjectConversation(projectId, id);
      await Promise.all([
        loadRecentsInternal(),
        loadConversationsInternal({ refreshOnly: true }),
      ]);
      message.success("会话已移动到项目。");
      return true;
    } catch (error) {
      message.error(error instanceof Error ? error.message : String(error));
      return false;
    }
  }, [stateRef, dispatch, loadConversationsInternal, loadRecentsInternal, message, openProjectConversation]);

  const deleteConversation = useCallback(async (id: string) => {
    const { userId, conversationId } = stateRef.current;
    try {
      await apiDeleteConversation(id, { userId });
      if (conversationId === id) {
        bumpGeneration();
        writeStorage(conversationStorageKey(userId), "");
        dispatch({ type: "conversationSelected", conversationId: null });
      }
      await Promise.all([
        loadConversationsInternal({ refreshOnly: true }),
        loadRecentsInternal(),
      ]);
      return true;
    } catch (error) {
      message.error(error instanceof Error ? error.message : String(error));
      return false;
    }
  }, [stateRef, bumpGeneration, dispatch, loadConversationsInternal, loadRecentsInternal, message]);

  const selectConversation = useCallback(
    (conversationId: string) => {
      selectConversationInternal(conversationId);
    },
    [selectConversationInternal],
  );

  const loadMoreConversations = useCallback(async () => {
    await loadConversationsInternal({ append: true, refreshOnly: false });
  }, [loadConversationsInternal]);

  const loadMoreRecents = useCallback(async () => {
    await loadRecentsInternal(true);
  }, [loadRecentsInternal]);

  const refreshTaskConversations = useCallback(async (signal: AbortSignal) => {
    const snapshot = stateRef.current;
    const generation = generationRef.current;
    const data = await listConversations({ userId: snapshot.userId, taskOnly: true, limit: 100 }, signal);
    if (signal.aborted || !contextMatches(generation, { userId: snapshot.userId })) return;
    dispatch({ type: "taskConversationsUpdated", items: data.items });
  }, [stateRef, contextMatches, dispatch]);

  const refreshConversations = useCallback(async () => {
    await loadConversationsInternal({ append: false, refreshOnly: true });
  }, [loadConversationsInternal]);

  /** 新建按钮只切到空白聊天页，不向服务端创建记录。 */
  const startNewConversation = useCallback((targetProjectId?: string | null) => {
    const snapshot = stateRef.current;
    if (!snapshot.contextReady) return;
    const projectId = targetProjectId ?? "";
    if (projectId && !snapshot.projects.some((project) => project.id === projectId)) return;
    const currentDraftUnsent = (!snapshot.conversationId && !snapshot.activeLocalSubmissionId) || (
      Boolean(snapshot.conversationId) &&
      snapshot.conversationId === snapshot.draftConversationId &&
      !snapshot.optimisticConversations.some((item) => item.id === snapshot.conversationId)
    );
    if (snapshot.projectId === projectId && currentDraftUnsent) return;
    abortActiveDataRequests();
    bumpGeneration();
    writeStorage(projectStorageKey(snapshot.userId), projectId);
    writeStorage(conversationStorageKey(snapshot.userId), "");
    dispatch({ type: "newDraftStarted", projectId });
    dispatch({ type: "runStatus", runStatus: null });
    if (projectId && projectId !== snapshot.projectId) {
      void loadConversationsInternal({ refreshOnly: true });
    }
  }, [stateRef, abortActiveDataRequests, bumpGeneration, dispatch, loadConversationsInternal]);

  /** 首次发送或普通会话附件上传时才创建持久会话。 */
  const createConversationInternal = useCallback(async () => {
    const snapshot = stateRef.current;
    if (!snapshot.contextReady || snapshot.status?.status !== "ready") {
      message.error("服务仍在准备中，请稍候再试。");
      return null;
    }
    const projectId = snapshot.projectId;
    const generation = bumpGeneration();
    const { userId } = snapshot;
    dispatch({ type: "creating", creating: true });
    try {
      const conversation = await apiCreateConversation({
        userId,
        projectId: projectId || null,
      });
      if (!contextMatches(generation, { userId, projectId })) {
        return null;
      }
      writeStorage(conversationStorageKey(userId), conversation.id);
      bumpGeneration();
      dispatch({ type: "conversationCreated", conversation });
      return conversation;
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") {
        return null;
      }
      message.error(
        error instanceof Error
          ? error.message
          : "会话创建失败，输入内容已保留。",
      );
      return null;
    } finally {
      dispatch({ type: "creating", creating: false });
    }
  }, [stateRef,
    bumpGeneration,
    contextMatches,
    dispatch,
    message,
  ]);

  const ensureConversation = useCallback(() => {
    const snapshot = stateRef.current;
    if (snapshot.conversationId) {
      return Promise.resolve({ id: snapshot.conversationId, project_id: snapshot.projectId || null });
    }
    if (creationPromiseRef.current) return creationPromiseRef.current;
    const promise = createConversationInternal();
    creationPromiseRef.current = promise;
    void promise.finally(() => {
      if (creationPromiseRef.current === promise) creationPromiseRef.current = null;
    });
    return promise;
  }, [stateRef, createConversationInternal]);

  const markConversationSubmitted = useCallback((conversationId: string, projectId: string, content: string, localOnly = false) => {
    const title = content.trim().replace(/\s+/g, " ").slice(0, 30) || "附件消息";
    dispatch({ type: "conversationSubmitted", conversation: {
      id: conversationId,
      project_id: projectId || null,
      title,
      updated_at: new Date().toISOString(),
      localOnly,
    } });
  }, [dispatch]);

  const identifyConversationSubmission = useCallback((localId: string, conversationId: string) => {
    dispatch({ type: "conversationSubmissionIdentified", localId, conversationId });
  }, [dispatch]);

  const cancelConversationSubmission = useCallback((conversationId: string) => {
    dispatch({ type: "conversationSubmissionFailed", conversationId });
  }, [dispatch]);

  const acknowledgeConversationRows = useCallback((conversationIds: string[]) => {
    if (conversationIds.some((id) => stateRef.current.optimisticConversations.some((item) => item.id === id))) {
      dispatch({ type: "conversationListed", conversationIds });
    }
  }, [stateRef, dispatch]);

  const markConversationStarted = useCallback((conversationId: string, projectId: string) => {
    dispatch({ type: "conversationStarted", conversationId });
    if (stateRef.current.projectId === projectId) void loadConversationsInternal({ refreshOnly: true });
    else if (!projectId) void loadRecentsInternal();
  }, [stateRef, dispatch, loadConversationsInternal, loadRecentsInternal]);

  const setBusy = useCallback((busy: boolean) => {
    dispatch({ type: "busy", busy });
  }, [dispatch]);

  const setRunStatus = useCallback((runStatus: RunStatus | null) => {
    dispatch({ type: "runStatus", runStatus });
  }, [dispatch]);

  const selectModel = useCallback((modelId: string) => {
    const snapshot = stateRef.current;
    const option = snapshot.modelOptions.find((item) => item.id === modelId);
    if (!option || !option.available) return;
    dispatch({
      type: "modelsLoaded",
      items: snapshot.modelOptions,
      selectedModelId: modelId,
    });
  }, [stateRef, dispatch]);

  const attachStream = useCallback((controller: AbortController | null, conversationId?: string | null) => {
    const key = conversationId ?? stateRef.current.conversationId ?? "";
    if (controller) {
      if (key) streamControllersRef.current.set(key, controller);
      return;
    }
    if (key) {
      streamControllersRef.current.delete(key);
      return;
    }
    streamControllersRef.current.clear();
  }, [stateRef]);

  // 启动引导：轮询 /api/status，ready 后按当前会话加载项目及会话。
  useEffect(() => {
    let cancelled = false;
    let timer: number | undefined;
    const streams = streamControllersRef.current;

    const fail = (err: unknown) => {
      const text = err instanceof Error ? err.message : String(err);
      dispatch({
        type: "status",
        status: {
          status: "error",
          message: text,
          provider: "",
          model: "",
          mcp_servers: [],
          skills: [],
          database: "",
          memory_store: "",
        },
      });
    };

    const bootstrap = async () => {
      try {
        await Promise.all([
          loadModelsInternal(),
          loadProjectsInternal(),
          loadSkillsInternal(),
        ]);
        if (cancelled) return;
        await Promise.all([
          loadConversationsInternal({
            append: false,
            refreshOnly: false,
            autoSelect: true,
          }),
          loadRecentsInternal(),
        ]);
        if (cancelled) return;
        dispatch({ type: "bootstrapped" });
      } catch (error) {
        if (!cancelled) fail(error);
      }
    };

    const poll = async () => {
      try {
        const status = await getStatus();
        if (cancelled) return;
        dispatch({ type: "status", status });
        if (status.status === "ready") {
          await bootstrap();
          return;
        }
        if (status.status === "starting") {
          timer = window.setTimeout(() => void poll(), 1200);
        }
      } catch (error) {
        // 状态接口失败进入 error 态，不再轮询。
        if (!cancelled) fail(error);
      }
    };

    void poll();
    return () => {
      cancelled = true;
      if (timer !== undefined) window.clearTimeout(timer);
      for (const controller of streams.values()) {
        controller.abort();
      }
      streams.clear();
      dataControllerRef.current?.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const value = useMemo<Context>(
    () => ({
      store,
      getCurrentContext,
      changeUser,
      openProject,
      openProjectConversation,
      openRecent,
      closeProject,
      createProject,
      updateProject,
      deleteProject,
      updateConversation,
      moveConversationToProject,
      deleteConversation,
      selectConversation,
      loadMoreConversations,
      loadMoreRecents,
      refreshConversations,
      refreshTaskConversations,
      refreshSkills: loadSkillsInternal,
      refreshModels: loadModelsInternal,
      account, users, refreshUsers, smsLogin,
      selectModel,
      startNewConversation,
      ensureConversation,
      markConversationSubmitted,
      identifyConversationSubmission,
      cancelConversationSubmission,
      acknowledgeConversationRows,
      markConversationStarted,
      setBusy,
      setRunStatus,
      attachStream,
      markConversationRunning,
      markConversationIdle,
    }),
    [
      store,
      getCurrentContext,
      changeUser,
      openProject,
      openProjectConversation,
      openRecent,
      closeProject,
      createProject,
      updateProject,
      deleteProject,
      updateConversation,
      moveConversationToProject,
      deleteConversation,
      selectConversation,
      loadMoreConversations,
      loadMoreRecents,
      refreshConversations,
      refreshTaskConversations,
      loadSkillsInternal,
      loadModelsInternal,
      account, users, refreshUsers, smsLogin,
      selectModel,
      startNewConversation,
      ensureConversation,
      markConversationSubmitted,
      identifyConversationSubmission,
      cancelConversationSubmission,
      acknowledgeConversationRows,
      markConversationStarted,
      setBusy,
      setRunStatus,
      attachStream,
      markConversationRunning,
      markConversationIdle,
    ],
  );

  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useSession<S extends Scope = "all">(scope?: S): Commands & Slice<S> {
  const context = useContext(SessionContext);
  if (!context) throw new Error("useSession 必须在 SessionProvider 内使用。");
  const { store } = context;
  const snapshot = useSyncExternalStore(store.subscribe, () => store.snapshot(scope ?? "all" as S));
  return useMemo(() => ({ ...context, ...snapshot }), [context, snapshot]);
}
