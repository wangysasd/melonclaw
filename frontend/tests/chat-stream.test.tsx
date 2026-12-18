import fs from "node:fs";
import path from "node:path";
import { historyMessage } from "../src/state/chatStream";
import type { Message } from "../src/types/api";
import { useUnreadChat } from "../src/hooks/useUnreadChat";
import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { SessionContextValue } from "../src/state/session";
import type { ConversationHistory, StreamEvent } from "../src/types/api";
import { useChatStream } from "../src/hooks/useChatStream";
import { INITIAL_CHAT_STATE, reducer } from "../src/state/chatStream";
import { ApiError, apiRequest, getConversationHistory, retryAttachmentParse } from "../src/api/client";
import { sendApprovalStream, sendMessageStream } from "../src/api/stream";

const mocks = vi.hoisted(() => ({ session: {} as SessionContextValue, message: { error: vi.fn(), info: vi.fn() } }));
vi.mock("../src/state/session", () => ({ useSession: () => mocks.session }));
vi.mock("antd", () => ({ App: { useApp: () => ({ message: mocks.message }) } }));
vi.mock("../src/api/client", async (importOriginal) => ({ ...await importOriginal<typeof import("../src/api/client")>(), getConversationHistory: vi.fn(), apiRequest: vi.fn(), retryAttachmentParse: vi.fn() }));
vi.mock("../src/api/stream", () => ({ sendMessageStream: vi.fn(), sendApprovalStream: vi.fn(), sendUserInputStream: vi.fn() }));
const scroll = { isNearBottom: () => true, scrollToBottom: vi.fn() };
const emptyHistory: ConversationHistory = { conversation: { id: "c1", title: "Test" }, items: [], pending_approval: null };
function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>((r) => { resolve = r; }); return { promise, resolve }; }

// Callers decide whether history must settle before sending.
const mountChat = () => renderHook(() => useChatStream({ scroll }));
function controlledStream() {
  const end = deferred<void>();
  let emit!: (event: StreamEvent, eventId?: number) => void;
  vi.mocked(sendMessageStream).mockImplementation((_id, _input, handlers) => {
    emit = handlers.onEvent;
    return end.promise;
  });
  return { get emit() { return emit; }, resolve: end.resolve };
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.session = {
    conversationId: "c1", userId: "u", projectId: "p", epoch: 1,
    selectedModelId: "deepseek-flash",
    modelOptions: [{ id: "deepseek-flash", display_name: "DeepSeek Flash", source: "system", provider: "deepseek", provider_key: "deepseek", model: "deepseek-v4-flash", available: true, is_default: true }],
    contextReady: true, busy: false, conversationCreating: false, projects: [{ id: "p", name: "p" }], status: { status: "ready" },
    runningConversationIds: [],
    recents: [], conversations: [],
    setBusy: vi.fn((value) => { mocks.session.busy = value; }),
    setRunStatus: vi.fn((value) => { mocks.session.runStatus = value; }),
    markConversationRunning: vi.fn((id: string) => {
      if (!mocks.session.runningConversationIds.includes(id)) mocks.session.runningConversationIds.push(id);
      mocks.session.busy = true;
    }),
    markConversationIdle: vi.fn((id: string) => {
      mocks.session.runningConversationIds = mocks.session.runningConversationIds.filter((item) => item !== id);
      if (mocks.session.runningConversationIds.length === 0) mocks.session.busy = false;
    }),
    attachStream: vi.fn(), refreshConversations: vi.fn().mockResolvedValue(undefined),
    markConversationSubmitted: vi.fn(), identifyConversationSubmission: vi.fn(), cancelConversationSubmission: vi.fn(),
    markConversationStarted: vi.fn(),
  } as unknown as SessionContextValue;
  vi.mocked(getConversationHistory).mockResolvedValue(emptyHistory);
});

describe("chat run lifecycle", () => {
  it("places streamed attachments on their user message before the assistant response", async () => {
    const attachment = { attachment_id: "image-1", kind: "image", file_name: "图.png", media_type: "image/png", size_bytes: 5, parse_status: "processed" } as const;
    vi.mocked(sendMessageStream).mockImplementationOnce(async (_id, _input, { onEvent }) => {
      onEvent({ type: "message_started", conversation_id: "c1", request_id: "r1", user_message_id: "u1", message_id: "a1", attachments: [attachment] });
      onEvent({ type: "completed", message_id: "a1", content: "这是图片", execution_snapshot: { steps: [], observations: [] } });
    });
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    await act(async () => { await result.current.sendMessage("附件写的啥", null, undefined, ["image-1"]); });
    const user = result.current.state.messages.find((message) => message.id === "u1");
    const assistant = result.current.state.messages.find((message) => message.id === "a1");
    expect(user?.attachments).toEqual([attachment]);
    expect(assistant?.attachments ?? []).toEqual([]);
  });

  it("retains the draft when an image cannot be prepared for the selected text model", async () => {
    const ocr = deferred<Awaited<ReturnType<typeof retryAttachmentParse>>>();
    vi.mocked(retryAttachmentParse).mockReturnValueOnce(ocr.promise);
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    const submitted = vi.fn();
    const attachmentsPrepared = vi.fn();
    let sending!: Promise<void>;
    act(() => {
      sending = result.current.sendMessage("请读图片", null, undefined, ["image"], [], submitted, ["image"], attachmentsPrepared);
    });
    expect(retryAttachmentParse).toHaveBeenCalledWith("image", expect.objectContaining({ modelId: "deepseek-flash" }));
    expect(result.current.preparingAttachments).toBe(true);
    await act(async () => {
      ocr.resolve({
        attachment_id: "image", kind: "image", file_name: "image.png", media_type: "image/png",
        size_bytes: 5, parse_status: "failed", parse_error_message: "没有识别到可用文字。",
      });
      await sending;
    });
    expect(result.current.preparingAttachments).toBe(false);
    expect(mocks.message.error).toHaveBeenCalledWith("没有识别到可用文字。");
    expect(attachmentsPrepared).toHaveBeenCalledWith([
      expect.objectContaining({ attachment_id: "image", parse_status: "failed" }),
    ]);
    expect(submitted).not.toHaveBeenCalled();
    expect(sendMessageStream).not.toHaveBeenCalled();
  });

  it("can retry a queued image when preparation failed before starting a message", async () => {
    const firstReply = deferred<void>();
    const image = { attachment_id: "image", kind: "image", file_name: "image.png", media_type: "image/png", size_bytes: 5 } as const;
    vi.mocked(retryAttachmentParse)
      .mockResolvedValueOnce({ ...image, parse_status: "failed", parse_error_message: "OCR 服务繁忙，请稍后重试。" })
      .mockResolvedValueOnce({ ...image, parse_status: "processed" });
    vi.mocked(sendMessageStream)
      .mockImplementationOnce(async (_id, _input, { onEvent }) => {
        onEvent({ type: "message_started", conversation_id: "c1", request_id: "r1", user_message_id: "u1", message_id: "a1" });
        await firstReply.promise;
        onEvent({ type: "completed", message_id: "a1", content: "A", execution_snapshot: { steps: [], observations: [] } });
      })
      .mockImplementationOnce(async (_id, _input, { onEvent }) => {
        onEvent({ type: "message_started", conversation_id: "c1", request_id: "r2", user_message_id: "u2", message_id: "a2" });
        onEvent({ type: "completed", message_id: "a2", content: "B", execution_snapshot: { steps: [], observations: [] } });
      });
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    let first!: Promise<void>;
    act(() => { first = result.current.sendMessage("A"); });
    await act(() => result.current.sendMessage("B", null, undefined, ["image"], [], undefined, ["image"]));
    await act(async () => { firstReply.resolve(); await first; });
    expect(result.current.queue?.blocked).toEqual({
      reason: "OCR 服务繁忙，请稍后重试。", attachmentPreparationFailed: true,
    });
    expect(result.current.queue?.items[0]?.attachmentIds).toEqual(["image"]);
    expect(sendMessageStream).toHaveBeenCalledTimes(1);
    await act(() => result.current.sendQueued());
    expect(retryAttachmentParse).toHaveBeenCalledTimes(2);
    expect(vi.mocked(sendMessageStream).mock.calls.map(([, input]) => input.content)).toEqual(["A", "B"]);
    expect(result.current.queue?.items).toEqual([]);
  });

  it("acknowledges local submission before the stream and restores a rejected draft", async () => {
    const response = deferred<void>();
    vi.mocked(sendMessageStream).mockImplementationOnce(() => response.promise.then(() => {
      throw new ApiError(400, "请求被拒绝");
    }));
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    const submitted = vi.fn();
    const accepted = vi.fn();
    let sending!: Promise<void>;
    act(() => { sending = result.current.sendMessage("原草稿", null, accepted, [], [], submitted); });
    expect(submitted).toHaveBeenCalledTimes(1);
    expect(accepted).not.toHaveBeenCalled();
    await act(async () => { response.resolve(); await sending; });
    expect(result.current.state.restoreDraft).toBe("原草稿");
  });

  it("keeps an accepted user message in history without restoring it after the assistant fails", async () => {
    const errorCode = "agent_execution_failed";
    vi.mocked(sendMessageStream).mockImplementationOnce(async (_id, _input, { onEvent }) => {
      onEvent({ type: "message_started", conversation_id: "c1", request_id: "r1", user_message_id: "u1", message_id: "a1" });
      onEvent({ type: "error", message_id: "a1", error_code: errorCode, message: "助手回复失败" });
    });
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));

    await act(() => result.current.sendMessage("原草稿"));

    expect(result.current.state.messages).toMatchObject([
      { id: "u1", role: "user", content: "原草稿", optimistic: false },
      { id: "a1", role: "assistant", status: "failed", errorCode },
    ]);
    expect(result.current.state.restoreDraft).toBeNull();
    expect(sendMessageStream).toHaveBeenCalledTimes(1);
  });

  it("blocks a queued message when its original model disappears", async () => {
    const first = deferred<void>();
    vi.mocked(sendMessageStream).mockImplementationOnce(async (conversationId, _, { onEvent }) => {
      onEvent({ type: "message_started", conversation_id: conversationId, request_id: "A", user_message_id: "u", message_id: "a" });
      await first.promise;
      onEvent({ type: "completed", message_id: "a", content: "ok", execution_snapshot: { steps: [], observations: [] } });
    });
    const { result, rerender } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    let task!: Promise<void>;
    act(() => { task = result.current.sendMessage("A"); });
    await act(async () => { await result.current.sendMessage("B"); });
    mocks.session = { ...mocks.session, selectedModelId: "other",
      modelOptions: [{ ...mocks.session.modelOptions[0], id: "other" }] };
    rerender();
    await act(async () => { first.resolve(); await task; });
    expect(sendMessageStream).toHaveBeenCalledTimes(1);
    expect(result.current.queue?.items[0]?.content).toBe("B");
    expect(result.current.queue?.blocked?.reason).toMatch(/模型/);
  });

  it("dispatches queued messages once in order, including after switching conversations", async () => {
    const finish: (() => void)[] = [];
    vi.mocked(sendMessageStream).mockImplementation(async (conversationId, input, { onEvent }) => {
      const id = input.content;
      onEvent({ type: "message_started", conversation_id: conversationId, request_id: id, user_message_id: `u-${id}`, message_id: id });
      await new Promise<void>((resolve) => finish.push(resolve));
      onEvent({ type: "completed", message_id: id, content: id, execution_snapshot: { steps: [], observations: [] } });
    });
    const { result, rerender } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    let first!: Promise<void>;
    act(() => { first = result.current.sendMessage("A"); });
    await act(async () => {
      await result.current.sendMessage("B", "skill", undefined, ["file"], ["kb"]);
      await result.current.sendMessage("C");
    });
    expect(result.current.queue?.items.map((item) => item.content)).toEqual(["B", "C"]);
    expect(sendMessageStream).toHaveBeenCalledTimes(1);
    const [second, third] = result.current.queue!.items;
    act(() => result.current.moveQueued(third.id, second.id));
    expect(result.current.queue?.items.map((item) => item.content)).toEqual(["C", "B"]);
    mocks.session = { ...mocks.session, conversationId: "c2", selectedModelId: "other", epoch: 2 };
    rerender();
    expect(result.current.queue).toBeUndefined();
    await act(async () => { finish[0](); await first; });
    await act(async () => { finish[1](); });
    expect(vi.mocked(sendMessageStream).mock.calls[2].slice(0, 2)).toEqual([
      "c1", expect.objectContaining({ content: "B", modelId: "deepseek-flash", skillId: "skill", attachmentIds: ["file"], knowledgeBaseIds: ["kb"] }),
    ]);
    expect(vi.mocked(sendMessageStream).mock.calls.map(([id, input]) => [id, input.content])).toEqual([
      ["c1", "A"], ["c1", "C"], ["c1", "B"],
    ]);
    await act(async () => { finish[2](); });
  });

  it("waits for the original round to finish after approval", async () => {
    vi.mocked(sendMessageStream).mockImplementationOnce(async (_id, _input, { onEvent }) => {
      onEvent({ type: "message_started", conversation_id: "c1", request_id: "r", user_message_id: "u1", message_id: "a1" });
      onEvent({ type: "approval_required", request: {
        approval_batch_id: "batch", assistant_message_id: "a1",
        interrupts: [{ id: "approval", actions: [] }],
      } });
    }).mockImplementationOnce(async (_id, _input, { onEvent }) => {
      onEvent({ type: "message_started", conversation_id: "c1", request_id: "r2", user_message_id: "u2", message_id: "a2" });
      onEvent({ type: "completed", message_id: "a2", content: "B", execution_snapshot: { steps: [], observations: [] } });
    });
    vi.mocked(sendApprovalStream).mockImplementationOnce(async (_id, _input, { onEvent }) => {
      onEvent({ type: "completed", message_id: "a1", content: "A", execution_snapshot: { steps: [], observations: [] } });
    });
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    await act(() => result.current.sendMessage("A"));
    await act(() => result.current.sendMessage("B"));
    expect(sendMessageStream).toHaveBeenCalledTimes(1);
    await act(() => result.current.submitApproval([]));
    expect(vi.mocked(sendMessageStream).mock.calls.map(([, input]) => input.content)).toEqual(["A", "B"]);
  });

  it("keeps the queue after stopping even if a completion frame arrives", async () => {
    const gate = deferred<void>();
    vi.mocked(sendMessageStream).mockImplementation(async (_id, _input, { onEvent }) => {
      onEvent({ type: "message_started", conversation_id: "c1", request_id: "r", user_message_id: "u1", message_id: "a1" });
      await gate.promise;
      onEvent({ type: "completed", message_id: "a1", content: "finished", execution_snapshot: { steps: [], observations: [] } });
    });
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    let first!: Promise<void>;
    act(() => { first = result.current.sendMessage("A"); });
    await act(() => result.current.sendMessage("B"));
    act(() => { result.current.stopCurrent(); });
    await act(async () => { gate.resolve(); await first; });
    expect(sendMessageStream).toHaveBeenCalledTimes(1);
    expect(result.current.queue?.blocked?.messageId).toBe("a1");
    expect(result.current.queue?.items[0].content).toBe("B");
    const assistant = { id: "a1", role: "assistant", content: "finished", execution_snapshot: { steps: [], observations: [] }, artifacts: [] };
    vi.mocked(getConversationHistory).mockResolvedValueOnce({ ...emptyHistory, items: [{ ...assistant, status: "pending" }] });
    await act(() => result.current.sendQueued());
    expect(sendMessageStream).toHaveBeenCalledTimes(1);
    vi.mocked(getConversationHistory).mockResolvedValueOnce({ ...emptyHistory, items: [{ ...assistant, status: "completed" }] });
    await act(() => result.current.sendQueued());
    expect(vi.mocked(sendMessageStream).mock.calls.map(([, input]) => input.content)).toEqual(["A", "B"]);
  });

  it("starts syncing a task created during chat without reloading history", async () => {
    Object.defineProperty(document, "hidden", { configurable: true, value: false });
    const { result, rerender, unmount } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    const historyCalls = vi.mocked(getConversationHistory).mock.calls.length;
    mocks.session.recents = [{ id: "c1", title: "新任务", task_id: "task" }];
    rerender();
    await waitFor(() => expect(result.current.state.conversationTaskId).toBe("task"));
    vi.mocked(apiRequest).mockResolvedValueOnce({ conversation_id: "c1", items: [
      { id: "report", seq: 3, role: "assistant", content: "后台报告", status: "completed", execution_snapshot: { steps: [], observations: [] }, artifacts: [],
        display_metadata: { task_run: { run_id: "run", task_id: "task", name: "任务", status: "succeeded", trigger_type: "schedule", queued_at: "2026-10-15T01:00:00Z" } } },
    ] });
    act(() => { document.dispatchEvent(new Event("visibilitychange")); });
    await waitFor(() => expect(result.current.state.messages.at(-1)?.content).toBe("后台报告"));
    expect(apiRequest).toHaveBeenCalledWith("/api/tasks/task/messages?after_seq=0", { signal: expect.any(AbortSignal) });
    expect(getConversationHistory).toHaveBeenCalledTimes(historyCalls);
    unmount();
  });

  it("loads a delivered reply from older pages while preserving the active stream", async () => {
    const ref = { path: "/outputs/report.html" };
    const latest = { id: "latest", role: "assistant", content: "最新回复", status: "completed", execution_snapshot: { steps: [], observations: [] }, artifacts: [] };
    const old = { ...latest, id: "old", content: "[报告](/outputs/report.html)", artifacts: [ref] };
    vi.mocked(getConversationHistory).mockResolvedValue({ ...emptyHistory, items: [latest] });
    let emit!: (event: StreamEvent) => void;
    let finish!: () => void;
    vi.mocked(sendMessageStream).mockImplementation((_id, _input, { onEvent }) => new Promise<void>((resolve) => {
      emit = onEvent; finish = resolve;
      emit({ type: "message_started", conversation_id: "c1", request_id: "r", user_message_id: "live-user", message_id: "live" });
      emit({ type: "text", text: "正在回答" });
    }));
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    let sending!: Promise<void>;
    act(() => { sending = result.current.sendMessage("继续"); });
    await waitFor(() => expect(result.current.state.messages.at(-1)?.content).toBe("正在回答"));
    vi.mocked(getConversationHistory)
      .mockResolvedValueOnce({ ...emptyHistory, items: [latest], next_before_seq: 42 })
      .mockResolvedValueOnce({ ...emptyHistory, items: [old], next_before_seq: null });
    const controller = new AbortController();
    await act(async () => { expect(await result.current.loadMessage("old", controller.signal)).toBe(true); });
    expect(getConversationHistory).toHaveBeenLastCalledWith({ conversationId: "c1", userId: "u", beforeSeq: 42, limit: 100 }, controller.signal);
    expect(result.current.state.messages.map((item) => item.id)).toEqual(["old", "latest", "live-user", "live"]);
    expect(result.current.state.messages[0].artifacts).toEqual([ref]);
    expect(result.current.state.messages.at(-1)?.content).toBe("正在回答");
    expect(result.current.isRunning).toBe(true);
    await act(async () => {
      emit({ type: "completed", message_id: "live", content: "完成", execution_snapshot: { steps: [], observations: [] }, artifacts: [ref] });
      emit({ type: "done", terminal_reason: "completed" });
      finish(); await sending;
    });
    expect(result.current.state.messages.at(-1)?.artifacts).toEqual([ref]);
    expect(sendMessageStream).toHaveBeenCalledTimes(1);
  });

  it("ignores an artifact history page after switching conversations", async () => {
    const page = deferred<ConversationHistory>();
    const { result, rerender } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    vi.mocked(getConversationHistory).mockReturnValueOnce(page.promise);
    let locating!: Promise<boolean>;
    act(() => { locating = result.current.loadMessage("old", new AbortController().signal); });
    mocks.session = { ...mocks.session, conversationId: "c2", epoch: 2 };
    rerender();
    await waitFor(() => expect(result.current.state.conversationId).toBe("c2"));
    await act(async () => {
      page.resolve({ ...emptyHistory, items: [{ id: "old", role: "assistant", content: "旧内容", status: "completed", execution_snapshot: { steps: [], observations: [] }, artifacts: [] }] });
      expect(await locating).toBe(false);
    });
    expect(result.current.state.messages.some((item) => item.id === "old")).toBe(false);
  });

  it("preserves reasoning and JSON when reloading completed history", async () => {
    const content = '<think>历史分析</think>{"tools":[]}正文';
    vi.mocked(getConversationHistory).mockResolvedValue({ ...emptyHistory, items: [
      { id: "a1", role: "assistant", content, status: "completed", execution_snapshot: { steps: [
        { id: "s1", ordinal: 0, status: "completed", content, is_final: true, tool_calls: [] },
      ] } },
    ] });
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    expect(result.current.state.messages[0].content).toBe(content);
    expect(result.current.state.messages[0].steps[0].content).toBe(content);
  });

  it("sends MCP JSON once while keeping optimistic messages, sidebar and error drafts redacted", async () => {
    mocks.session.conversationId = "c2";
    mocks.session.projectId = "";
    mocks.session.draftConversationId = "c2";
    vi.mocked(sendMessageStream).mockRejectedValue(new Error("发送失败"));
    const raw = '安装 MCP\n```json\n{"mcpServers":{"demo":{"url":"https://example.test/mcp","headers":{"Authorization":"Bearer secret-fixture"}}}}\n```';
    const { result } = mountChat();
    await act(async () => { await Promise.resolve(); });
    await act(() => result.current.sendMessage(raw));
    expect(vi.mocked(sendMessageStream).mock.calls[0][1].content).toBe(raw);
    expect(JSON.stringify(mocks.session.markConversationSubmitted.mock.calls)).not.toContain("secret-fixture");
    expect(JSON.stringify(result.current.state.messages)).not.toContain("secret-fixture");
    expect(result.current.state.restoreDraft).not.toContain("secret-fixture");
  });

  it("sends the real environment instruction while keeping optimistic and failed drafts redacted", async () => {
    vi.mocked(sendMessageStream).mockRejectedValue(new Error("提交失败"));
    const raw = "设置环境变量 SERVICE_TOKEN=synthetic-environment-secret";
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    await act(() => result.current.sendMessage(raw));

    expect(vi.mocked(sendMessageStream).mock.calls[0][1].content).toBe(raw);
    expect(JSON.stringify(result.current.state.messages)).not.toContain("synthetic-environment-secret");
    expect(result.current.state.restoreDraft).not.toContain("synthetic-environment-secret");
    expect(result.current.state.restoreDraft).toContain("值不显示在聊天中");
  });

  it("does not put an old conversation's history error on a new blank page", () => {
    const blank = reducer({ ...INITIAL_CHAT_STATE, conversationId: null }, { type: "historyFailed", conversationId: "c1", error: "旧会话加载失败" });
    expect(blank.error).toBeNull();
  });

  it("reveals a new conversation on send before the first server event", async () => {
    mocks.session.conversationId = null;
    mocks.session.projectId = "";
    mocks.session.draftConversationId = null;
    const creation = deferred<void>();
    mocks.session.ensureConversation = vi.fn(async () => {
      await creation.promise;
      mocks.session.conversationId = "c2";
      mocks.session.draftConversationId = "c2";
      return { id: "c2", project_id: null };
    });
    mocks.session.markConversationStarted = vi.fn();
    let finishStream!: () => void;
    vi.mocked(sendMessageStream).mockImplementation((_id, _input, { onEvent }) => new Promise<void>((resolve) => {
      finishStream = () => {
        onEvent({ type: "message_started", conversation_id: "c2", request_id: "r2", user_message_id: "u2", message_id: "a2" });
        onEvent({ type: "completed", message_id: "a2", content: "收到", execution_snapshot: { steps: [], observations: [] } });
        onEvent({ type: "done", terminal_reason: "completed" });
        resolve();
      };
    }));
    const { result } = mountChat();
    await act(async () => { await Promise.resolve(); });
    let sending!: Promise<void>;
    act(() => { sending = result.current.sendMessage("第一条消息"); });
    expect(mocks.session.markConversationSubmitted).toHaveBeenCalledWith(expect.stringMatching(/^local:/), "", "第一条消息", true);
    expect(mocks.session.identifyConversationSubmission).not.toHaveBeenCalled();
    await act(async () => { creation.resolve(); await Promise.resolve(); });
    await waitFor(() => expect(mocks.session.identifyConversationSubmission).toHaveBeenCalledWith(expect.stringMatching(/^local:/), "c2"));
    expect(mocks.session.markConversationStarted).not.toHaveBeenCalled();
    await act(async () => { finishStream(); await sending; });
    expect(mocks.session.ensureConversation).toHaveBeenCalledTimes(1);
    expect(mocks.session.markConversationStarted).toHaveBeenCalledWith("c2", "");
    expect(mocks.session.cancelConversationSubmission).not.toHaveBeenCalled();
    expect(result.current.state.messages[0]?.content).toBe("第一条消息");
  });

  it("removes the temporary sidebar row when the first send fails before acceptance", async () => {
    mocks.session.conversationId = "c2";
    mocks.session.projectId = "";
    mocks.session.draftConversationId = "c2";
    vi.mocked(sendMessageStream).mockRejectedValue(new Error("发送失败"));
    const { result } = mountChat();
    await act(async () => { await Promise.resolve(); });
    await act(() => result.current.sendMessage("第一条消息"));
    expect(mocks.session.markConversationSubmitted).toHaveBeenCalledWith("c2", "", "第一条消息");
    expect(mocks.session.cancelConversationSubmission).toHaveBeenCalledWith("c2");
    expect(mocks.session.markConversationStarted).not.toHaveBeenCalled();
  });

  it("removes the local row if creating the conversation fails", async () => {
    mocks.session.conversationId = null;
    mocks.session.projectId = "";
    mocks.session.ensureConversation = vi.fn().mockResolvedValue(null);
    const { result } = mountChat();
    await act(async () => { await Promise.resolve(); });
    await act(() => result.current.sendMessage("第一条消息"));
    const localId = vi.mocked(mocks.session.markConversationSubmitted).mock.calls[0]?.[0];
    expect(localId).toMatch(/^local:/);
    expect(mocks.session.cancelConversationSubmission).toHaveBeenCalledWith(localId);
    expect(sendMessageStream).not.toHaveBeenCalled();
  });

  it("sends the selected model ID and records it on the streaming reply", async () => {
    vi.mocked(sendMessageStream).mockImplementation(async (_id, _input, { onEvent }) => {
      onEvent({
        type: "message_started",
        conversation_id: "c1",
        request_id: "r",
        user_message_id: "u1",
        message_id: "a1",
        model: {
          id: "deepseek-flash",
          display_name: "DeepSeek Flash",
          provider: "deepseek",
          model: "deepseek-v4-flash",
        },
      });
      onEvent({ type: "completed", message_id: "a1", content: "你好", execution_snapshot: { steps: [], observations: [] } });
      onEvent({ type: "done", terminal_reason: "completed" });
    });
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    await act(() => result.current.sendMessage("test", "tushare-fetcher"));
    expect(vi.mocked(sendMessageStream).mock.calls[0]?.[1]).toMatchObject({
      modelId: "deepseek-flash",
      skillId: "tushare-fetcher",
    });
    expect(result.current.state.messages[1]).toMatchObject({
      content: "你好",
      model: { id: "deepseek-flash", model: "deepseek-v4-flash" },
    });
  });

  it("re-syncs history only when the reply is a receipt without further execution", async () => {
    // 正常跑完的流自己会推进 UI，不需要额外拉取历史。
    vi.mocked(sendMessageStream).mockImplementation(async (_id, _input, { onEvent }) => {
      onEvent({ type: "completed", message_id: "a1", content: "你好", execution_snapshot: { steps: [], observations: [] } });
      onEvent({ type: "done", terminal_reason: "completed" });
    });
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    const baseline = vi.mocked(getConversationHistory).mock.calls.length;
    await act(() => result.current.sendMessage("test"));
    await waitFor(() => expect(mocks.session.busy).toBe(false));
    expect(vi.mocked(getConversationHistory).mock.calls.length).toBe(baseline);

    // 幂等重试的回执流不会继续执行：必须回到服务端对账，否则用户只看到卡片
    // 消失、然后什么都没发生。
    vi.mocked(sendMessageStream).mockImplementation(async (_id, _input, { onEvent }) => {
      onEvent({ type: "user_input_accepted", interaction_id: "i1", assistant_message_id: "a2" });
      onEvent({ type: "done", terminal_reason: "already_accepted" });
    });
    await act(() => result.current.sendMessage("再提一次"));
    await waitFor(() =>
      expect(vi.mocked(getConversationHistory).mock.calls.length).toBeGreaterThan(baseline),
    );
  });

  it("explains an unresolved round instead of leaving it blank", async () => {
    // 答案已收但这一轮没跑完：历史里必须说清楚发生了什么、下一步怎么做，
    // 而不是留一条空消息让用户干等。
    vi.mocked(getConversationHistory).mockResolvedValue({
      ...emptyHistory,
      items: [
        {
          role: "assistant",
          id: "a1",
          status: "failed",
          error_code: "user_input_recovery_required",
          content: "",
          execution_snapshot: { steps: [], observations: [] },
          display_metadata: {},
        },
      ],
      pending_interaction: null,
    });
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.messages[0]?.content).toContain("发新消息"));
    expect(result.current.state.userQuestion).toBeNull();
  });

  it("turns a stale pending round into a notice and keeps the composer usable", async () => {
    // 服务端遗留的 pending 轮次（如 Web 进程重启）：不能设置全局 error——
    // ChatView 在 error 存在时禁用输入框，会把「发新消息解锁」这唯一的出口堵死。
    vi.mocked(getConversationHistory).mockResolvedValue({
      ...emptyHistory,
      items: [
        {
          role: "assistant",
          id: "a1",
          status: "pending",
          content: "",
          execution_snapshot: { steps: [], observations: [] },
          display_metadata: {},
        },
      ],
      pending_interaction: null,
    });
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.messages[0]?.content).toContain("发送新消息"));
    expect(result.current.state.error).toBeNull();
    expect(mocks.session.busy).toBe(false);
    expect(mocks.session.runStatus).toBeNull();
  });

  it("allows a new message to replace an expired question", async () => {
    mocks.session.busy = true;
    vi.mocked(getConversationHistory).mockResolvedValue({
      ...emptyHistory,
      pending_interaction: {
        kind: "user_question",
        schema_version: 2,
        interaction_id: "i-expired",
        interrupt_id: "interrupt-expired",
        assistant_message_id: "a-expired",
        questions: [
          {
            id: "q1",
            question: "已经过期的问题",
            options: [],
            allow_custom_answer: true,
            multi_select: false,
          },
        ],
        expires_at: "2020-01-01T00:00:00Z",
      },
    });
    vi.mocked(sendMessageStream).mockImplementation(async (_id, _input, { onEvent }) => {
      onEvent({
        type: "message_started",
        conversation_id: "c1",
        request_id: "r-new",
        user_message_id: "u-new",
        message_id: "a-new",
      });
      onEvent({ type: "completed", message_id: "a-new", content: "新一轮", execution_snapshot: { steps: [], observations: [] } });
      onEvent({ type: "done", terminal_reason: "completed" });
    });
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.userQuestion).not.toBeNull());
    await act(() => result.current.sendMessage("开始新一轮"));
    expect(sendMessageStream).toHaveBeenCalledOnce();
    expect(result.current.state.userQuestion).toBeNull();
  });

  it("ignores a late history response after sending", async () => {
    const history = deferred<ConversationHistory>();
    vi.mocked(getConversationHistory).mockReturnValue(history.promise);
    vi.mocked(sendMessageStream).mockImplementation(async (_id, _input, { onEvent }) => {
      onEvent({ type: "message_started", conversation_id: "c1", request_id: "r", user_message_id: "u1", message_id: "a1" });
      onEvent({ type: "text", text: "你好" });
      onEvent({ type: "approval_required", request: {
        approval_batch_id: "batch-approval",
        assistant_message_id: "a-new",
        interrupts: [{ id: "approval", actions: [] }],
      } });
    });
    const { result } = mountChat();
    await act(() => result.current.sendMessage("test"));
    await act(async () => { history.resolve(emptyHistory); });
    expect(result.current.state.messages.map((m) => m.content)).toEqual(["test", "你好"]);
    expect(result.current.state.historyLoading).toBe(false);
    expect(result.current.state.messages[1].status).toBe("interrupted");
    expect(mocks.session.runStatus).toBe("waiting");
  });
  it("ends streaming on premature EOF and retains the partial answer", async () => {
    vi.mocked(sendMessageStream).mockImplementation(async (_id, _input, { onEvent }) => { onEvent({ type: "text", text: "partial" }); });
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    // A real server sends message_started before text.
    vi.mocked(sendMessageStream).mockImplementation(async (_id, _input, { onEvent }) => {
      onEvent({ type: "message_started", conversation_id: "c1", request_id: "r", user_message_id: "u1", message_id: "a1" });
      onEvent({ type: "text", text: "partial" });
    });
    await act(() => result.current.sendMessage("test"));
    expect(result.current.state.messages[1]).toMatchObject({ content: "partial", status: "pending", errorCode: "network_disconnected" });
    expect(result.current.state.error).toContain("连接意外结束");
    expect(mocks.session.busy).toBe(false); expect(mocks.session.runStatus).toBe("failed");
  });
  it("does not let done erase a preceding error", async () => {
    vi.mocked(sendMessageStream).mockImplementation(async (_id, _input, { onEvent }) => {
      onEvent({ type: "error", message: "网络中断" }); onEvent({ type: "done", terminal_reason: "transport_error" });
    });
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    await act(() => result.current.sendMessage("test"));
    expect(result.current.state.error).toBe("网络中断"); expect(mocks.session.runStatus).toBe("failed");
  });
  it("preserves every content delta and the completed snapshot", async () => {
    const stream = controlledStream();
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    let task!: Promise<void>;
    act(() => { task = result.current.sendMessage("test"); });
    await waitFor(() => expect(stream.emit).toBeDefined());
    expect(mocks.session.runStatus).toBe("starting");
    act(() => stream.emit({ type: "run_phase", phase: "selecting_tools" }));
    act(() => stream.emit({ type: "text", text: '<think>正在分析' }));
    expect(result.current.state.messages[1].content).toBe('<think>正在分析');
    expect(mocks.session.runStatus).toBe("responding");
    act(() => stream.emit({ type: "text", text: '</think>{"tools":[]}' }));
    expect(result.current.state.messages[1].content).toBe('<think>正在分析</think>{"tools":[]}');
    const content = '<think>正在分析</think>{"tools":[]}正文';
    act(() => stream.emit({ type: "completed", message_id: "a1", content, execution_snapshot: { steps: [], observations: [] } }));
    await act(async () => { stream.emit({ type: "done", terminal_reason: "completed" }); stream.resolve(); await task; });
    expect(result.current.state.messages[1].content).toBe(content);
  });
  it("clears approval only after resume is accepted and can show a subsequent interrupt", async () => {
    const approval = {
      approval_batch_id: "batch-first",
      assistant_message_id: "a1",
      interrupts: [{ id: "first", actions: [{ name: "write_file", args: "{}", description: "写文件", allowed_decisions: ["approve", "reject"] }] }],
    };
    vi.mocked(getConversationHistory).mockResolvedValue({ ...emptyHistory, pending_approval: approval, items: [{ id: "a1", role: "assistant", content: "", status: "interrupted", execution_snapshot: { steps: [], observations: [] } }] });
    const stream = deferred<void>(); let emit!: (event: StreamEvent) => void;
    vi.mocked(sendApprovalStream).mockImplementation((_id, _input, { onEvent }) => { emit = onEvent; return stream.promise; });
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.approval?.interrupts[0]?.id).toBe("first"));
    let task!: Promise<void>; act(() => { task = result.current.submitApproval([{ type: "reject" }]); });
    expect(result.current.state.approval?.interrupts[0]?.id).toBe("first");
    expect(result.current.state.messages[0].approvalReceipts).toBeUndefined();
    act(() => emit({ type: "message_started", conversation_id: "c1", request_id: "r", user_message_id: null, message_id: "a1", resuming: true }));
    expect(result.current.state.approval).toBeNull(); expect(result.current.state.messages[0].status).toBe("streaming");
    expect(result.current.state.messages[0].approvalReceipts).toEqual([{ batchId: "batch-first", actions: [{ name: "write_file", decision: "reject" }] }]);
    await act(async () => { emit({ type: "approval_required", request: {
      approval_batch_id: "batch-second",
      assistant_message_id: "a1",
      interrupts: [{ id: "second", actions: [] }],
    } }); stream.resolve(); await task; });
    expect(result.current.state.approval?.interrupts[0]?.id).toBe("second");
    expect(vi.mocked(sendApprovalStream).mock.calls[0]?.[1]).toMatchObject({
      approvalBatchId: "batch-first",
      assistantMessageId: "a1",
    });
  });
  it("drops a redelivered SSE frame using the server frame id", async () => {
    const stream = controlledStream();
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    let task!: Promise<void>;
    act(() => { task = result.current.sendMessage("test"); });
    await waitFor(() => expect(stream.emit).toBeDefined());
    act(() => {
      stream.emit({ type: "message_started", conversation_id: "c1", request_id: "r", user_message_id: "u1", message_id: "a1" }, 1);
      stream.emit({ type: "assistant_step_started", message_id: "a1", step: { id: "run:step:0", ordinal: 0, content: "", status: "streaming", is_final: false, tool_calls: [] } }, 2);
      stream.emit({ type: "assistant_text_delta", message_id: "a1", step_id: "run:step:0", delta: "你好" }, 3);
      // 同一帧重复投递：序号没有增长，必须被丢弃。
      stream.emit({ type: "assistant_text_delta", message_id: "a1", step_id: "run:step:0", delta: "你好" }, 3);
    });
    await waitFor(() => expect(result.current.state.messages[1].steps?.[0].content).toBe("你好"));
    expect(result.current.state.messages[1].steps).toHaveLength(1);
    act(() => stream.emit({ type: "completed", message_id: "a1", content: "你好", execution_snapshot: { steps: [], observations: [] } }, 4));
    act(() => stream.emit({ type: "done", terminal_reason: "completed" }, 5));
    stream.resolve();
    await act(async () => { await task; });
  });

  it("flushes batched text before the next non-text event", async () => {
    const stream = controlledStream();
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    let task!: Promise<void>;
    act(() => { task = result.current.sendMessage("test"); });
    await waitFor(() => expect(stream.emit).toBeDefined());
    act(() => {
      stream.emit({ type: "message_started", conversation_id: "c1", request_id: "r", user_message_id: "u1", message_id: "a1" });
      stream.emit({ type: "assistant_step_started", message_id: "a1", step: { id: "run:step:0", ordinal: 0, content: "", status: "streaming", is_final: false, tool_calls: [] } });
      stream.emit({ type: "assistant_text_delta", message_id: "a1", step_id: "run:step:0", delta: "你" });
      stream.emit({ type: "assistant_text_delta", message_id: "a1", step_id: "run:step:0", delta: "好" });
      stream.emit({ type: "assistant_text_delta", message_id: "a1", step_id: "run:step:0", delta: "分析", content_kind: "reasoning" });
      stream.emit({ type: "assistant_text_delta", message_id: "a1", step_id: "run:step:0", delta: "答复", content_kind: "text" });
      stream.emit({ type: "assistant_text_delta", message_id: "a1", step_id: "run:step:0", delta: "核对", content_kind: "reasoning" });
      stream.emit({ type: "run_phase", phase: "processing" });
    });
    expect(result.current.state.messages[1].steps[0].content_blocks).toEqual([
      { type: "text", text: "你好" }, { type: "reasoning", text: "分析" },
      { type: "text", text: "答复" }, { type: "reasoning", text: "核对" },
    ]);
    await act(async () => {
      stream.emit({ type: "completed", message_id: "a1", content: "你好", execution_snapshot: { steps: [], observations: [] } });
      stream.emit({ type: "done", terminal_reason: "completed" });
      stream.resolve();
      await task;
    });
  });

  it("does not mark an old completed answer as failed when a new request fails before starting", () => {
    const state = { ...INITIAL_CHAT_STATE, messages: [{ id: "old", role: "assistant" as const, content: "done", status: "completed" as const, markdown: true, observations: [], steps: [], phases: [] }] };
    expect(reducer(state, { type: "streamFailed", message: "draft", error: "offline" }).messages[0].status).toBe("completed");
  });
  it("tracks the conversation's own project for attachment hydration", () => {
    // 历史 authoritative：附件作用域跟会话归属走，不跟侧栏当前项目走。
    const loaded = reducer(INITIAL_CHAT_STATE, {
      type: "historyLoaded", conversationId: "c1", title: "t", projectId: "p1",
      messages: [], approval: null, userQuestion: null,
    });
    expect(loaded.conversationProjectId).toBe("p1");
    // 乐观发送沿用发送时的作用域；切会话/重载时清零。
    const optimisticUser = { id: "u", role: "user" as const, content: "hi", status: null, markdown: false, observations: [], steps: [], phases: [] };
    const optimisticAssistant = { id: "a", role: "assistant" as const, content: "", status: "streaming" as const, markdown: false, observations: [], steps: [], phases: [] };
    const optimistic = reducer(loaded, { type: "optimistic", conversationId: "c1", projectId: "p1", user: optimisticUser, assistant: optimisticAssistant });
    expect(optimistic.conversationProjectId).toBe("p1");
    expect(reducer(optimistic, { type: "reset", conversationId: null }).conversationProjectId).toBeNull();
    expect(reducer(optimistic, { type: "historyLoading", conversationId: "c1" }).conversationProjectId).toBe("p1");
  });
  it("an old stream cannot detach the new conversation's controller", async () => {
    const first = deferred<void>(); const second = deferred<void>();
    let emitFirst!: (event: StreamEvent) => void;
    vi.mocked(sendMessageStream).mockImplementationOnce((_id, _input, { onEvent }) => {
      emitFirst = onEvent;
      return first.promise;
    }).mockImplementationOnce(() => second.promise);
    const { result, rerender } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    let firstTask!: Promise<void>; act(() => { firstTask = result.current.sendMessage("one"); });
    mocks.session = { ...mocks.session, conversationId: "c2", epoch: 2, selectedModelId: "deepseek-pro" };
    rerender(); await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    // busy 跟随当前视图：旧会话在后台跑不影响新会话的发送态。
    expect(mocks.session.busy).toBe(false);
    expect(result.current.runningConversationIds).toEqual(["c1"]);
    // 多会话并发：切走后新会话仍可发送，不被旧会话阻塞。
    let secondTask!: Promise<void>; act(() => { secondTask = result.current.sendMessage("two"); });
    expect(vi.mocked(sendMessageStream).mock.calls[0]?.[1].modelId).toBe("deepseek-flash");
    expect(vi.mocked(sendMessageStream).mock.calls[1]?.[1].modelId).toBe("deepseek-pro");
    // 旧会话的终态事件只写旧会话缓存，不影响当前视图与新会话的流。
    act(() => emitFirst({ type: "completed", message_id: "old", content: "old answer", execution_snapshot: { steps: [], observations: [] } }));
    expect(mocks.session.busy).toBe(true);
    expect(result.current.state.messages.map((item) => item.content)).toEqual(["two", ""]);
    expect([...mocks.session.runningConversationIds]).toEqual(["c2"]);
    await act(async () => { first.resolve(); await firstTask; });
    // 旧流结束只注销自己：新会话仍在跑，busy 保持。
    expect(mocks.session.busy).toBe(true);
    expect([...mocks.session.runningConversationIds]).toEqual(["c2"]);
    await act(async () => { second.resolve(); await secondTask; });
  });
  it("forces history sync after returning to a conversation with a stale stream ref", async () => {
    const stream = deferred<void>();
    vi.mocked(sendMessageStream).mockImplementation(() => stream.promise);
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    let task!: Promise<void>;
    act(() => { task = result.current.sendMessage("test"); });
    await waitFor(() => expect(vi.mocked(sendMessageStream)).toHaveBeenCalled());
    const initialHistoryCalls = vi.mocked(getConversationHistory).mock.calls.length;
    act(() => result.current.reloadHistory());
    await waitFor(() => expect(vi.mocked(getConversationHistory).mock.calls.length).toBe(initialHistoryCalls + 1));
    stream.resolve();
    await act(async () => { await task; });
  });
  it("stops the visible run explicitly and marks it cancelled", async () => {
    let emit!: (event: StreamEvent) => void;
    let streamSignal!: AbortSignal;
    let rejectStream!: (reason?: unknown) => void;
    vi.mocked(sendMessageStream).mockImplementation((_id, _input, { onEvent, signal }) => {
      emit = onEvent;
      streamSignal = signal!;
      return new Promise<void>((_resolve, reject) => {
        rejectStream = reject;
        signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
      });
    });
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    let task!: Promise<void>;
    act(() => { task = result.current.sendMessage("test"); });
    await waitFor(() => expect(streamSignal).toBeDefined());
    act(() => {
      emit({ type: "message_started", conversation_id: "c1", request_id: "r", user_message_id: "u1", message_id: "a1" });
    });
    expect(result.current.isRunning).toBe(true);
    act(() => {
      emit({ type: "assistant_step_started", message_id: "a1", step: { id: "s1", ordinal: 0, content: "", status: "streaming", is_final: false, tool_calls: [] } });
      emit({ type: "assistant_text_delta", message_id: "a1", step_id: "s1", delta: "停止前收到的过程" });
      emit({ type: "assistant_tool_call", message_id: "a1", step_id: "s1", call: { call_id: "w", name: "write_file", status: "running", batch_index: 0 } });
      emit({ type: "assistant_tool_result", message_id: "a1", step_id: "s1", call_id: "w", result: { call_id: "w", name: "write_file", status: "completed", batch_index: 0, result_preview: "written" } });
      emit({ type: "assistant_tool_call", message_id: "a1", step_id: "s1", call: { call_id: "e", name: "execute", status: "running", batch_index: 1 } });
    });
    let stopped!: boolean;
    act(() => { stopped = result.current.stopCurrent(); });
    expect(stopped).toBe(true);
    expect(streamSignal.aborted).toBe(true);
    // 显式取消立即本地收尾，不等后端对账。
    expect(result.current.state.messages.at(-1)).toMatchObject({ status: "cancelled", steps: [{ content: "停止前收到的过程", tool_calls: [{ call_id: "w", status: "completed", result_preview: "written" }, { call_id: "e", status: "running" }] }] });
    expect(result.current.isRunning).toBe(false);
    expect(mocks.session.busy).toBe(false);
    await act(async () => {
      rejectStream(new DOMException("aborted", "AbortError"));
      await task;
    });
    // abort 后的流静默结束，不把 cancelled 覆盖成 failed。
    expect(result.current.state.messages.at(-1)).toMatchObject({ status: "cancelled" });
  });
  it("keeps the conversation stream alive while another conversation is selected", async () => {
    const stream = deferred<void>(); let streamSignal!: AbortSignal; let emit!: (event: StreamEvent) => void;
    let historyCalls = 0;
    vi.mocked(getConversationHistory).mockImplementation(async () => {
      historyCalls += 1;
      return historyCalls >= 3
        ? { ...emptyHistory, items: [{ id: "a1", role: "assistant", content: "", status: "pending", execution_snapshot: { steps: [], observations: [] } }] }
        : emptyHistory;
    });
    vi.mocked(sendMessageStream).mockImplementation((_id, _input, { onEvent, signal }) => {
      emit = onEvent;
      streamSignal = signal!;
      return stream.promise;
    });
    const { result, rerender } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    let task!: Promise<void>;
    act(() => { task = result.current.sendMessage("test"); });
    await waitFor(() => expect(streamSignal).toBeDefined());
    act(() => {
      mocks.session = { ...mocks.session, conversationId: "c2", epoch: 2 };
      rerender();
    });
    expect(streamSignal.aborted).toBe(false);
    await waitFor(() => expect(mocks.session.busy).toBe(false));
    act(() => emit({ type: "approval_required", request: {
      approval_batch_id: "batch-background",
      assistant_message_id: "a1",
      interrupts: [{ id: "background", actions: [] }],
    } }));
    expect(mocks.session.busy).toBe(false);
    act(() => emit({ type: "run_phase", phase: "thinking" }));
    expect(mocks.session.runStatus).toBeNull();
    expect(result.current.state.approval).toBeNull();
    act(() => {
      mocks.session = { ...mocks.session, conversationId: "c1", epoch: 3 };
      rerender();
    });
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    act(() => emit({ type: "text", text: "继续输出" }));
    expect(result.current.state.messages.at(-1)?.content).toBe("继续输出");
    act(() => emit({ type: "completed", message_id: "a1", content: "继续输出", execution_snapshot: { steps: [], observations: [] } }));
    act(() => emit({ type: "done", terminal_reason: "completed" }));
    stream.resolve();
    await act(async () => { await task; });
  });
});

it("refreshes the current user's skills after the install tool returns", async () => {
  mocks.session.refreshSkills = vi.fn().mockResolvedValue(undefined);
  vi.mocked(sendMessageStream).mockImplementation(async (_id, _input, { onEvent }) => {
    onEvent({ type: "message_started", conversation_id: "c1", request_id: "r1", user_message_id: "u1", message_id: "a1" });
    onEvent({ type: "assistant_tool_result", message_id: "a1", step_id: "step", call_id: "install", result: {
      call_id: "install", name: "confirm_skill_install", batch_index: 0, status: "completed",
      result_preview: '{"status":"installed"}',
    } });
    onEvent({ type: "completed", message_id: "a1", content: "安装成功", execution_snapshot: { steps: [], observations: [] } });
    onEvent({ type: "done", terminal_reason: "completed" });
  });
  const { result } = mountChat();
  await act(async () => { await Promise.resolve(); });
  await act(() => result.current.sendMessage("安装 Skill"));
  expect(mocks.session.refreshSkills).toHaveBeenCalledTimes(1);
});

it("keeps the selected knowledge bases on the send context and streams them with the request", async () => {
  let received: Parameters<typeof sendMessageStream>[1] | undefined;
  vi.mocked(sendMessageStream).mockImplementation(async (_id, input, { onEvent }) => {
    received = input;
    onEvent({ type: "message_started", conversation_id: "c1", request_id: "r1", user_message_id: "u1", message_id: "a1" });
    onEvent({ type: "completed", message_id: "a1", content: "有来源", execution_snapshot: { steps: [], observations: [] } });
    onEvent({ type: "done", terminal_reason: "completed" });
  });
  const { result } = mountChat();
  await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
  await act(async () => { await result.current.sendMessage("查询资料", null, undefined, [], ["kb-a", "kb-b"]); });
  expect(received?.knowledgeBaseIds).toEqual(["kb-a", "kb-b"]);
});


describe("safe error recovery", () => {
  it("keeps an unacknowledged network request and only reads history on sync", async () => {
    vi.mocked(sendMessageStream).mockRejectedValue(new ApiError(0, "断线"));
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    await act(() => result.current.sendMessage("写文件"));
    expect(result.current.state.messages).toHaveLength(2);
    expect(result.current.state.messages[1]).toMatchObject({ status: "pending", errorCode: "network_disconnected" });
    expect(result.current.state.restoreDraft).toBeNull();
    act(() => result.current.reloadHistory());
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    expect(sendMessageStream).toHaveBeenCalledTimes(1);
  });
});


describe("recovery synchronization regressions", () => {
  it("fetches first-message history after a lost acknowledgement and exits draft state", async () => {
    mocks.session.draftConversationId = "c1";
    vi.mocked(sendMessageStream).mockRejectedValue(new ApiError(0, "断线"));
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    await act(() => result.current.sendMessage("写文件"));
    expect(result.current.state.messages).toHaveLength(2);
    expect(getConversationHistory).not.toHaveBeenCalled();
    vi.mocked(getConversationHistory).mockResolvedValue({ ...emptyHistory, items: [
      { id: "u1", role: "user", content: "写文件", status: "completed", execution_snapshot: { steps: [], observations: [] } },
      { id: "a1", role: "assistant", content: "已完成", status: "completed", execution_snapshot: { steps: [], observations: [] } },
    ] });
    await act(async () => { result.current.reloadHistory(); });
    expect(getConversationHistory).toHaveBeenCalledTimes(1);
    expect(result.current.state.messages.map((item) => item.id)).toEqual(["u1", "a1"]);
    expect(mocks.session.markConversationStarted).toHaveBeenCalledWith("c1", "");
    expect(sendMessageStream).toHaveBeenCalledTimes(1);
  });

  it("keeps unconfirmed first-message content when history fails, then reconciles empty history", async () => {
    mocks.session.draftConversationId = "c1";
    vi.mocked(sendMessageStream).mockRejectedValue(new ApiError(0, "断线"));
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    await act(() => result.current.sendMessage("写文件"));
    const messages = result.current.state.messages;
    vi.mocked(getConversationHistory).mockRejectedValueOnce(new ApiError(0, "同步失败"));
    await act(async () => { result.current.reloadHistory(); });
    expect(result.current.state.messages).toEqual(messages);
    expect(result.current.state.error).toBe("同步失败");
    await act(async () => { result.current.reloadHistory(); });
    expect(getConversationHistory).toHaveBeenCalledTimes(2);
    expect(result.current.state.messages).toEqual([]);
    expect(mocks.session.markConversationStarted).not.toHaveBeenCalled();
    expect(sendMessageStream).toHaveBeenCalledTimes(1);
  });

  it("merges manual sync with live messages and continues accepting deltas", async () => {
    const stream = controlledStream();
    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
    let task!: Promise<void>;
    act(() => { task = result.current.sendMessage("继续任务"); });
    act(() => {
      stream.emit({ type: "message_started", conversation_id: "c1", request_id: "r", user_message_id: "u1", message_id: "a1" });
      stream.emit({ type: "assistant_step_started", message_id: "a1", step: { id: "s1", ordinal: 0, content: "已收到的过程", tool_calls: [], status: "streaming", is_final: false } });
    });
    vi.mocked(getConversationHistory).mockClear();
    vi.mocked(getConversationHistory).mockResolvedValue({ ...emptyHistory, items: [{ id: "a1", role: "assistant", content: "", status: "pending", execution_snapshot: { steps: [], observations: [] } }] });
    await act(async () => { result.current.reloadHistory(); });
    await waitFor(() => expect(getConversationHistory).toHaveBeenCalledTimes(1));
    expect(getConversationHistory).toHaveBeenCalledTimes(1);
    expect(result.current.state.messages.at(-1)?.steps).toHaveLength(1);
    act(() => {
      stream.emit({ type: "assistant_text_delta", message_id: "a1", step_id: "s1", delta: "，继续接收" });
      stream.emit({ type: "run_phase", phase: "thinking" });
    });
    expect(result.current.state.messages.at(-1)?.steps[0].content).toBe("已收到的过程，继续接收");
    await act(async () => {
      stream.emit({ type: "completed", message_id: "a1", content: "完成", execution_snapshot: { steps: [], observations: [] } });
      stream.emit({ type: "done", terminal_reason: "completed" });
      stream.resolve();
      await task;
    });
  });

  it("drains queued normal message after submitUIAction fails with 422", async () => {
    const uiCard = {
      version: 1 as const,
      ui_id: "ui_12345678",
      mode: "interactive" as const,
      title: "分析卡",
      spec: { root: "b", elements: { b: { type: "Button", props: { label: "提交" }, on: { press: { action: "submit_action" } } } } },
      submit: { action_id: "deep_analyze", button_id: "b", label: "提交", fields: {} },
    };
    vi.mocked(getConversationHistory).mockResolvedValue({
      ...emptyHistory,
      items: [
        { id: "u0", role: "user", content: "hi", status: "completed", execution_snapshot: { steps: [], observations: [] } },
        { id: "a0", role: "assistant", content: "done", status: "completed", execution_snapshot: { steps: [], observations: [] }, ui_specs: [uiCard] },
      ],
    });
    let rejectUi!: (reason?: unknown) => void;
    const uiPromiseRaw = new Promise<void>((_res, rej) => { rejectUi = rej; });
    const queuedStream = deferred<void>();
    vi.mocked(sendMessageStream)
      .mockImplementationOnce(() => uiPromiseRaw)
      .mockImplementationOnce(async (_id, _input, { onEvent }) => {
        onEvent({ type: "message_started", conversation_id: "c1", request_id: "r2", user_message_id: "u2", message_id: "a2" });
        onEvent({ type: "completed", message_id: "a2", content: "正常回答", execution_snapshot: { steps: [], observations: [] } });
        onEvent({ type: "done", terminal_reason: "completed" });
        queuedStream.resolve();
      });

    const { result } = mountChat();
    await waitFor(() => expect(result.current.state.historyLoading).toBe(false));

    let uiPromise!: Promise<boolean>;
    act(() => {
      uiPromise = result.current.submitUIAction(
        { source_assistant_message_id: "a0", ui_id: "ui_12345678", action_id: "deep_analyze", payload: {} },
        null,
        [],
        "提交",
      );
    });
    await act(async () => {
      await result.current.sendMessage("排队的普通问题");
    });
    expect(result.current.queue?.items).toHaveLength(1);

    rejectUi(new ApiError(422, "字段无效", "invalid_ui_action"));
    await expect(uiPromise).rejects.toThrow("字段无效");

    await queuedStream.promise;
    await waitFor(() => expect(result.current.queue?.items ?? []).toHaveLength(0));
    expect(result.current.queue?.blocked).toBeUndefined();
    expect(sendMessageStream).toHaveBeenCalledTimes(2);
  });
});


const source = JSON.parse(fs.readFileSync(path.resolve(process.cwd(), "../tests/fixtures/phase4-execution.json"), "utf8")) as {
  live: StreamEvent[];
  history: Message;
  disconnect_after: number;
  terminals: Record<string, StreamEvent>;
  resume: StreamEvent;
};

const expected = JSON.parse(fs.readFileSync(path.resolve(process.cwd(), "../tests/fixtures/phase5-execution.json"), "utf8"));
const shared = { ...source, history: expected.history, live: source.live.map(event => event.type === "completed"
  ? { ...expected.history, message_id: "a1", type: "completed" } : event) };

it("matches shared live and saved projection, including unread and disconnect reload", async () => {
  vi.mocked(sendMessageStream).mockImplementationOnce(async (_id, _input, { onEvent }) => {
    shared.live.forEach(event => onEvent(event));
  });
  const { result } = mountChat();
  await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
  await act(async () => { await result.current.sendMessage("整理材料", null); });
  const saved = historyMessage(shared.history, false);
  const live = result.current.state.messages.find(item => item.id === saved.id);
  expect(live).toMatchObject({ content: saved.content, steps: saved.steps, uiSpecs: saved.uiSpecs,
    artifacts: saved.artifacts, status: saved.status, observations: saved.observations });
  const previous = { ...saved, status: "pending" as const, steps: [], content: "", observations: [] };
  const unread = renderHook(({ messages, loading }) => useUnreadChat(messages, "u:c1", true, loading),
    { initialProps: { messages: [previous] as typeof saved[], loading: false } });
  unread.rerender({ messages: [saved], loading: false });
  expect(unread.result.current.hasUnread).toBe(true);
  unread.rerender({ messages: [], loading: true });
  unread.rerender({ messages: [saved], loading: false });
  expect(unread.result.current.hasUnread).toBe(false);
});

it.each(Object.entries(shared.terminals))("handles shared %s frames", async (status, terminal) => {
  vi.mocked(sendMessageStream).mockImplementationOnce(async (_id, _input, { onEvent }) => {
    shared.live.slice(0, shared.disconnect_after).forEach(event => onEvent(event));
    onEvent(terminal);
  });
  const { result } = mountChat();
  await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
  await act(async () => { await result.current.sendMessage("整理材料", null); });
  expect(result.current.state.messages.find(item => item.id === shared.history.id)?.status).toBe(status);
  if (status === "interrupted") {
    vi.mocked(sendApprovalStream).mockImplementationOnce(async (_id, _input, { onEvent }) => {
      onEvent(shared.resume);
      shared.live.slice(-2).forEach(event => onEvent(event));
    });
    await act(() => result.current.submitApproval([{ type: "approve" }]));
    expect(result.current.state.messages.find(item => item.id === shared.history.id)?.content).toBe(shared.history.content);
    expect(result.current.state.messages.find(item => item.id === shared.history.id)).toMatchObject(sharedProjection());
  }
});

it("catches up a truncated execution after the first history read still sees pending", async () => {
  const { result } = mountChat();
  await waitFor(() => expect(result.current.state.historyLoading).toBe(false));
  const reads = vi.mocked(getConversationHistory);
  const initial = reads.mock.calls.length;
  reads.mockResolvedValueOnce({ ...emptyHistory, items: [{ ...shared.history, status: "pending", execution_snapshot: {} }] })
    .mockResolvedValueOnce({ ...emptyHistory, items: [shared.history] });
  vi.mocked(sendMessageStream).mockImplementationOnce(async (_id, _input, { onEvent }) => {
    shared.live.slice(0, shared.disconnect_after).forEach(event => onEvent(event));
    throw new ApiError(0, "连接意外结束", "execution_gap");
  });
  await act(async () => { await result.current.sendMessage("整理材料", null); });
  await waitFor(() => expect(result.current.state.messages.find(item => item.id === "a1"))
    .toMatchObject({ ...sharedProjection(), status: "completed" }));
  expect(reads).toHaveBeenCalledTimes(initial + 2);
  expect(sendMessageStream).toHaveBeenCalledOnce();
});

function sharedProjection() {
  const { id, content, artifacts, ui_specs, execution_snapshot } = shared.history;
  const { steps, observations, through, timings, run_id } = execution_snapshot;
  return { id, content, artifacts, uiSpecs: ui_specs, steps, observations, through, timings, run_id };
}
