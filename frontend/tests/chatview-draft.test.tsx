import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ChatMessage } from "../src/state/chatStream";
import { ChatView } from "../src/components/ChatView";
import * as client from "../src/api/client";
import { copyText } from "../src/lib/clipboard";
import type { ConversationSummary, Project } from "../src/types/api";

vi.mock("../src/api/client", () => ({
  attachmentContentUrl: (id: string) => `/api/attachments/${id}/content`,
  deleteAttachment: vi.fn().mockResolvedValue(undefined),
  fetchAuthorizedBlob: vi.fn().mockResolvedValue(new Blob()),
  getAttachment: vi.fn(),
  getAttachmentCapabilities: vi.fn(),
  getConversationHistory: vi.fn(),
  retryAttachmentParse: vi.fn(),
  uploadAttachment: vi.fn(),
}));

vi.mock("../src/api/results", () => ({
  conversationArtifacts: vi.fn(async () => ({ items: [] })),
}));

vi.mock("../src/lib/clipboard", () => ({ copyText: vi.fn().mockResolvedValue(undefined) }));

const { speechSignals } = vi.hoisted(() => ({ speechSignals: [] as AbortSignal[] }));
vi.mock("../src/api/speech", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../src/api/speech")>();
  return {
    ...actual,
    synthesizeSpeech: vi.fn((_input: unknown, signal: AbortSignal) => {
      speechSignals.push(signal);
      return new Promise(() => undefined);
    }),
  };
});

vi.mock("antd", async (importOriginal) => {
  const actual = await importOriginal<typeof import("antd")>();
  return {
    ...actual,
    App: {
      ...actual.App,
      useApp: () => ({
        message: { error: vi.fn(), warning: vi.fn(), success: vi.fn(), info: vi.fn() },
        notification: {},
        modal: {},
      }),
    },
  };
});

const session = {
  users: [],
  userId: "u1",
  projectId: "",
  conversationId: "c1" as string | null,
  draftConversationId: null as string | null,
  contextReady: true,
  status: { status: "ready" },
  busy: false,
  runStatus: null as string | null,
  conversationCreating: false,
  projects: [] as Project[],
  conversations: [] as ConversationSummary[],
  recents: [] as ConversationSummary[],
  optimisticConversations: [] as ConversationSummary[],
  skills: [],
  skillsLoading: false,
  skillsError: null,
  modelOptions: [],
  selectedModelId: "",
  selectModel: vi.fn(),
  ensureConversation: vi.fn(async () => ({ id: "c-draft", project_id: null })),
  runningConversationIds: [],
};
vi.mock("../src/state/session", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../src/state/session")>();
  return { ...actual, useSession: () => session };
});

const chatState = {
  conversationId: "c1" as string | null,
  conversationTitle: "新会话",
  conversationProjectId: null as string | null,
  messages: [] as ChatMessage[],
  approval: null,
  userQuestion: null,
  historyLoading: false,
  restoreDraft: null,
  error: null,
};
const chatStub = {
  state: chatState,
  isRunning: false,
  runningConversationIds: [],
  stopCurrent: vi.fn(),
  sendMessage: vi.fn(),
  submitApproval: vi.fn(),
  submitUserInput: vi.fn(),
  clearRestoreDraft: vi.fn(),
  reloadHistory: vi.fn(),
  loadMessage: vi.fn(),
  moveQueued: vi.fn(),
  removeQueued: vi.fn(),
  sendQueued: vi.fn(),
};
vi.mock("../src/hooks/useChatStream", () => ({ useChatStream: () => chatStub }));

async function flush(times = 3): Promise<void> {
  for (let index = 0; index < times; index += 1) {
    await act(async () => { await Promise.resolve(); });
  }
}

// jsdom 的 div 没有 scrollTo：聊天视图切会话会滚到底，这里打桩。
if (typeof Element.prototype.scrollTo !== "function") {
  Element.prototype.scrollTo = function () { /* noop */ };
}

class FakeAudioContext {
  sampleRate: number;
  currentTime = 0;
  destination = {};
  constructor(options?: { sampleRate?: number }) {
    this.sampleRate = options?.sampleRate ?? 0;
    FakeAudioContext.created.push(this);
  }
  static created: FakeAudioContext[] = [];
  resume() { return Promise.resolve(); }
  close() { return Promise.resolve(); }
  createBuffer() { return { duration: 0, copyToChannel() { /* unused */ } }; }
  createBufferSource() { return { buffer: null, connect() { /* unused */ }, start() { /* unused */ }, onended: null }; }
}
vi.stubGlobal("AudioContext", FakeAudioContext);

beforeEach(() => {
  session.conversationId = "c1";
  session.draftConversationId = null;
  session.projectId = "";
  session.projects = [];
  session.conversations = [];
  session.recents = [];
  session.ensureConversation = vi.fn(async () => ({ id: "c-draft", project_id: null }));
  chatState.conversationId = "c1";
  chatState.conversationTitle = "新会话";
  chatState.conversationProjectId = null;
  chatState.restoreDraft = null;
  chatState.messages = [];
  vi.mocked(client.getAttachmentCapabilities).mockReset();
  vi.mocked(client.getAttachmentCapabilities).mockResolvedValue({
    items: [{ extension: ".txt", media_type: "text/plain", kind: "text", ocr: null }],
    max_file_bytes: 10, max_total_bytes: 25, max_per_message: 2,
    workspace_max_bytes: 100, image_max_pixels: 100, pdf_max_pages: 1, ocr_max_file_bytes: 10, ocr_max_pages: 1000,
  });
  vi.clearAllMocks();
  speechSignals.length = 0;
  FakeAudioContext.created = [];
});

describe("chatview draft", () => {
  it("copies the displayed user text from the footer outside the bubble", async () => {
    const userMessage: ChatMessage = {
      id: "user-copy", role: "user", content: "第一行\n\n第二行", status: "completed",
      markdown: false, events: [], assistantSteps: [], phases: [], artifacts: [],
    };
    chatState.messages = [
      userMessage,
      { ...userMessage, id: "user-hidden", content: "用户请求维护环境变量 EXAMPLE_TOKEN；草稿编号需隐藏" },
      { ...userMessage, id: "user-empty", content: "" },
    ];
    const { container } = render(<ChatView />);
    const bubble = within(container.querySelector("#message-user-copy .ant-bubble-content")! as HTMLElement);
    const footer = within(container.querySelector("#message-user-copy .ant-bubble-footer")! as HTMLElement);
    expect(bubble.queryByRole("button", { name: "复制", exact: true })).toBeNull();
    await act(async () => fireEvent.click(footer.getByRole("button", { name: "复制", exact: true })));
    expect(copyText).toHaveBeenNthCalledWith(1, "第一行\n\n第二行");
    expect(footer.getByRole("button", { name: "已复制", exact: true })).toBeTruthy();

    const redacted = within(container.querySelector("#message-user-hidden .ant-bubble-footer")! as HTMLElement);
    await act(async () => fireEvent.click(redacted.getByRole("button", { name: "复制", exact: true })));
    expect(copyText).toHaveBeenNthCalledWith(2, "维护环境变量 EXAMPLE_TOKEN（值已隐藏）");
    expect(within(container.querySelector("#message-user-empty")! as HTMLElement).queryByRole("button", { name: "复制" })).toBeNull();
  });

  it("renders task results with the ordinary assistant layout and no task actions or schedule labels", () => {
    const common: ChatMessage = { id: "normal", role: "assistant", content: "普通回复", status: "completed",
      markdown: true, events: [], assistantSteps: [], phases: [], artifacts: [] };
    chatState.messages = [common, { ...common, id: "scheduled", content: "日报正文", taskContext: { task_run: {
      run_id: "run", task_id: "task", name: "不应展示的任务名", status: "succeeded", trigger_type: "schedule",
      queued_at: "2026-10-15T01:00:00Z", scheduled_for: "2026-10-15T01:00:00Z", error_message: null,
      result_is_partial: false, cancel_requested: false,
    } } }];
    const { container } = render(<ChatView />);
    expect(screen.getByText("日报正文")).toBeTruthy();
    const normal = container.querySelector("#message-normal")!;
    const scheduled = container.querySelector("#message-scheduled")!;
    expect(scheduled.className).toBe(normal.className);
    expect(scheduled.querySelector(".assistant-avatar img")?.getAttribute("src"))
      .toBe(normal.querySelector(".assistant-avatar img")?.getAttribute("src"));
    expect(scheduled.querySelector(".message-author")?.textContent).toBe(normal.querySelector(".message-author")?.textContent);
    expect(scheduled.querySelector(".message-body")).toBeTruthy();
    expect(scheduled.querySelector(".message-actions")).toBeTruthy();
    const labels = [...scheduled.querySelectorAll(".message-actions button")].map((button) => button.textContent ?? "");
    expect(labels[0]).toContain("复制");
    expect(labels[1]).toContain("朗读");
    expect(screen.queryByRole("button", { name: /^举\s*报$/ })).toBeNull();
    expect(screen.queryByText("不应展示的任务名")).toBeNull();
    expect(screen.queryByText("定时触发")).toBeNull();
    expect(screen.queryByRole("button", { name: "任务配置" })).toBeNull();
    expect(screen.queryByRole("button", { name: "引用本次结果" })).toBeNull();
  });

  it("stops read-aloud when sending, stopping, switching, leaving, or unmounting", async () => {
    chatState.messages = [{
      id: "a1", role: "assistant", content: "可以朗读", status: "completed",
      markdown: true, events: [], assistantSteps: [], phases: [], artifacts: [],
    }];
    const view = render(<ChatView />);
    fireEvent.click(screen.getByRole("button", { name: "朗读" }));
    expect(FakeAudioContext.created[0]?.sampleRate).toBe(24000);
    expect(speechSignals[0]?.aborted).toBe(false);

    session.conversationId = "c2";
    chatState.conversationId = "c2";
    view.rerender(<ChatView />);
    expect(speechSignals[0]?.aborted).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "朗读" }));
    chatStub.isRunning = true;
    view.rerender(<ChatView />);
    fireEvent.click(screen.getByRole("button", { name: "停止生成" }));
    expect(speechSignals.at(-1)?.aborted).toBe(true);
    expect(chatStub.stopCurrent).toHaveBeenCalled();

    chatStub.isRunning = false;
    fireEvent.click(screen.getByRole("button", { name: "朗读" }));
    session.modelOptions = [{
      id: "m", display_name: "M", source: "system", provider: "p", provider_key: "p",
      model: "m", available: true, is_default: true, input_modalities: ["text"],
    }] as typeof session.modelOptions;
    session.selectedModelId = "m";
    view.rerender(<ChatView />);
    const input = screen.getByRole("textbox") as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: "下一句" } });
    fireEvent.click(screen.getByRole("button", { name: "发送" }));
    expect(speechSignals.at(-1)?.aborted).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "朗读" }));
    view.rerender(<ChatView active={false} />);
    expect(speechSignals.at(-1)?.aborted).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "朗读" }));
    view.unmount();
    expect(speechSignals.at(-1)?.aborted).toBe(true);
  });

  it.each(["running", "failed", "cancelled"] as const)("keeps task body visible with ordinary %s feedback", (status) => {
    chatState.messages = [{ id: "scheduled", role: "assistant", content: "已生成的正文", status: status === "running" ? "pending" : status,
      markdown: true, events: [], assistantSteps: [], phases: [], artifacts: [], taskContext: { task_run: {
        run_id: "run", task_id: "task", name: "任务", status, trigger_type: "schedule",
        queued_at: "2026-10-15T01:00:00Z", scheduled_for: null, error_message: null,
        result_is_partial: true, cancel_requested: false,
      } } }];
    render(<ChatView />);
    expect(screen.getByText("已生成的正文")).toBeTruthy();
    expect(screen.queryByText("执行状态待确认")).toBeNull();
    if (status === "running") {
      expect(screen.getByText("生成中")).toBeTruthy();
      expect(screen.queryByRole("button", { name: "朗读" })).toBeNull();
    }
    if (status === "failed" || status === "cancelled") expect(screen.getByRole("button", { name: "朗读" })).toBeTruthy();
    if (status === "failed") expect(screen.getByText("本次回复未完成，当前显示已接收的内容。")).toBeTruthy();
    if (status === "cancelled") expect(screen.getByText(/已停止生成/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "取消本次执行" })).toBeNull();
  });

  it("shows the project name before a project conversation title", () => {
    session.projectId = "p1";
    session.projects = [{ id: "p1", name: "第一个项目" }];
    session.conversations = [{ id: "c1", project_id: "p1", title: "新会话" }];
    chatState.conversationProjectId = "p1";
    const view = render(<ChatView />);
    expect(view.container.querySelector(".topbar-session-name")?.textContent).toBe("第一个项目/新会话");

    session.projects = [{ id: "p1", name: "已重命名项目" }];
    view.rerender(<ChatView />);
    expect(view.container.querySelector(".topbar-session-name")?.textContent).toBe("已重命名项目/新会话");
  });

  it("keeps ordinary conversation titles without a project prefix", () => {
    session.projectId = "p1";
    session.projects = [{ id: "p1", name: "第一个项目" }];
    session.conversations = [{ id: "c1", project_id: null, title: "新会话" }];
    const view = render(<ChatView />);
    expect(view.container.querySelector(".topbar-session-name")?.textContent).toBe("新会话");
  });

  it("切会话时清空旧草稿，新会话落到一张白纸", async () => {
    const view = render(<ChatView />);
    await flush();
    const input = screen.getByRole("textbox") as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: "旧会话没发出去的话" } });
    expect(input.value).toBe("旧会话没发出去的话");

    // 切到刚建好的新会话：草稿必须清空，否则看起来和没点新建一样。
    session.conversationId = "c2";
    chatState.conversationId = "c2";
    view.rerender(<ChatView />);
    await flush();
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("");
    expect(chatStub.clearRestoreDraft).toHaveBeenCalled();
    view.unmount();
  });

  it("空白新会话首次拖拽附件创建草稿会话时不卸载输入区并直接弹出上传框", async () => {
    session.conversationId = null;
    session.draftConversationId = null;
    chatState.conversationId = null;
    vi.mocked(client.deleteAttachment).mockResolvedValue(undefined);
    vi.mocked(client.uploadAttachment).mockResolvedValue({
      attachment_id: "att-1",
      file_name: "first.txt",
      kind: "text",
      media_type: "text/plain",
      size_bytes: 5,
      status: "staged",
      parse_status: "processed",
      first_frame_only: false,
    });
    const view = render(<ChatView />);
    await flush();

    // 模拟真实 SessionProvider：ensureConversation 创建草稿会话并触发 ChatView 重渲染。
    session.ensureConversation = vi.fn(async () => {
      session.conversationId = "c-draft";
      session.draftConversationId = "c-draft";
      view.rerender(<ChatView />);
      return { id: "c-draft", project_id: null };
    });

    const composer = view.container.querySelector(".composer") as HTMLElement;
    const dropped = new File(["hello"], "first.txt", { type: "text/plain" });
    fireEvent.drop(composer, { dataTransfer: { files: [dropped] } });
    await flush(5);

    expect(session.ensureConversation).toHaveBeenCalledTimes(1);
    expect(screen.getByText("点击选择文件，或把文件拖到这里")).toBeTruthy();
    expect(client.uploadAttachment).toHaveBeenCalledWith(
      { conversationId: "c-draft" },
      expect.objectContaining({ userId: "u1", file: dropped }),
      expect.anything(),
    );

    // 确认添加到输入区后，首条消息落库清掉 draftConversationId 也不会卸载 Composer。
    fireEvent.click(screen.getByRole("button", { name: "确认" }));
    await flush();
    expect(view.container.querySelector(".composer-attachments")?.textContent).toContain("first.txt");

    session.draftConversationId = null;
    view.rerender(<ChatView />);
    await flush();
    expect(view.container.querySelector(".composer-attachments")?.textContent).toContain("first.txt");

    // 真正切到另一个会话时，右侧文件栏与输入区附件按预期重置。
    fireEvent.click(screen.getByRole("button", { name: "查看会话或项目文件" }));
    expect(screen.getByLabelText("文件浏览器")).toBeTruthy();
    session.conversationId = "c-other";
    chatState.conversationId = "c-other";
    view.rerender(<ChatView />);
    await flush();
    expect(screen.queryByLabelText("文件浏览器")).toBeNull();
    expect(view.container.querySelector(".composer-attachments")).toBeNull();
    view.unmount();
  });
});


describe("long-running chat feedback", () => {
  const assistantMessage = (): ChatMessage => ({ id: "a1", role: "assistant", content: "", status: "streaming", markdown: false, events: [], assistantSteps: [], phases: ["responding"] });
  it("shows streaming text and reasoning in the message, then reconciles tool and final output", () => {
    const usageEvents = [
      { type: "model_usage", call_id: "main", kind: "main", status: "started", input_tokens: null, output_tokens: null },
      { type: "model_usage", call_id: "main", kind: "main", status: "completed", input_tokens: 31429, output_tokens: 2023 },
      { type: "model_usage", call_id: "main", kind: "main", status: "completed", input_tokens: 31429, output_tokens: 2023 },
      { type: "model_usage", call_id: "selector", kind: "selection", status: "completed", input_tokens: 10, output_tokens: 4 },
      { type: "context_usage", scope: "main", estimated_input_tokens: 14449, context_window: 1000000, summary_trigger_tokens: 800000 },
    ];
    const step = { id: "s1", ordinal: 0, content: "先分析临时回答", status: "streaming" as const, is_final: false, tool_calls: [], content_blocks: [
      { type: "reasoning" as const, text: "先分析" }, { type: "text" as const, text: "临时回答" },
    ] };
    chatState.messages = [{ ...assistantMessage(), events: usageEvents, assistantSteps: [step] }];
    const view = render(<ChatView />);
    expect(view.container.querySelector(".message-body")?.textContent).toContain("临时回答");
    expect(view.container.querySelector(".assistant-reasoning")?.textContent).toContain("先分析");
    expect(view.container.querySelector(".agent-execution-body .assistant-reasoning")).not.toBeNull();
    expect(view.container.querySelector(".message-token-usage")).toBeNull();
    expect(screen.queryByText(/模型用量|最近一次主模型上下文/)).toBeNull();

    const toolStep = { ...step, tool_calls: [{ call_id: "c1", name: "read_file", batch_index: 0, status: "running" as const }] };
    chatState.messages = [{ ...assistantMessage(), events: usageEvents, assistantSteps: [toolStep] }];
    view.rerender(<ChatView />);
    expect(view.container.querySelector(".message-body")?.textContent).not.toContain("临时回答");
    expect(view.container.querySelector(".agent-execution-body")?.textContent).toContain("临时回答");

    chatState.messages = [{ ...assistantMessage(), events: usageEvents, status: "completed", content: "最终答复", assistantSteps: [
      { ...toolStep, status: "completed", tool_calls: [{ ...toolStep.tool_calls[0], status: "completed" as const }] },
      { id: "s2", ordinal: 1, content: "最终答复", status: "completed", is_final: true, tool_calls: [] },
    ] }];
    view.rerender(<ChatView />);
    expect(view.container.querySelector(".message-body")?.textContent).toContain("最终答复");
    fireEvent.click(screen.getByRole("button", { name: /查看执行步骤/ }));
    expect(view.container.querySelector(".assistant-reasoning summary")?.textContent).toBe("思考过程");
    const execution = view.container.querySelector(".agent-execution")!;
    expect(execution.children[0].className).toBe("agent-execution-head");
    expect(execution.children[0].textContent).toContain("完成");
    expect(execution.children[1].className).toBe("agent-execution-body");
    expect(execution.querySelector(".agent-timeline")?.firstElementChild?.className).toBe("assistant-reasoning");
    expect(execution.querySelector(".agent-tool summary")?.textContent).toContain("读取文件");
    expect(execution.querySelector(".agent-execution-body")).not.toBeNull();
    expect(execution.textContent).not.toContain("查看耗时");
    expect(execution.textContent).not.toContain("最终答复");
    const usage = screen.getByLabelText("输入输出 token 数");
    expect(usage.textContent).toBe("输入 31439 | 输出 2027");
    expect(execution.contains(usage)).toBe(false);
    expect(view.container.querySelector(".message-body")!.compareDocumentPosition(usage) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(usage.compareDocumentPosition(view.container.querySelector(".message-actions")!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.queryByText(/模型用量|最近一次主模型上下文/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /查看执行步骤，完成/ }));
    expect(execution.querySelector(".agent-execution-body")).toBeNull();
    expect(execution.querySelector(".assistant-reasoning")).toBeNull();
    expect(view.container.querySelector(".message-body")?.textContent).toContain("最终答复");
    view.unmount();
  });
  it("marks new text while browsing history and keeps the scroll position until clicked", async () => {
    chatState.messages = [assistantMessage()];
    const view = render(<ChatView />);
    const conversation = screen.getByLabelText("聊天记录");
    Object.defineProperties(conversation, { scrollHeight: { value: 1000, configurable: true }, clientHeight: { value: 200, configurable: true } });
    conversation.scrollTop = 10;
    fireEvent.scroll(conversation);
    expect(screen.getByRole("button", { name: "回到最新消息" })).toBeTruthy();
    const scrollTo = vi.fn(); conversation.scrollTo = scrollTo;
    chatState.messages = [{ ...chatState.messages[0], content: "收到新内容" }];
    view.rerender(<ChatView />);
    const latest = screen.getByRole("button", { name: "有新内容 · 回到最新消息" });
    expect(conversation.scrollTop).toBe(10);
    expect(scrollTo).not.toHaveBeenCalled();
    vi.stubGlobal("matchMedia", () => ({ matches: true }));
    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => { callback(0); return 1; });
    fireEvent.click(latest);
    expect(scrollTo).toHaveBeenCalledWith({ top: 1000, behavior: "auto" });
    expect(screen.queryByRole("button", { name: "有新内容 · 回到最新消息" })).toBeNull();
    view.unmount(); vi.unstubAllGlobals();
  });
  it("shows stopped content and uncertain operations with a sync action", () => {
    chatState.messages = [{ ...assistantMessage(), status: "cancelled", content: "保留下来的回答", assistantSteps: [{
      id: "s", ordinal: 0, content: "过程说明", status: "running", is_final: false,
      tool_calls: [{ call_id: "c", name: "execute", batch_index: 0, status: "running", args_preview: '{"command":"job"}' }],
    }] }];
    const view = render(<ChatView />);
    expect(screen.getByText(/已保留：已收到的回答、过程文本/)).toBeTruthy();
    expect(screen.getByText("执行命令 · job")).toBeTruthy();
    expect(view.container.querySelector(".agent-tool.is-unknown")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "重新同步会话，核对结果" }));
    expect(chatStub.reloadHistory).toHaveBeenCalled();
    view.unmount();
  });
});


it("disables historical recovery buttons while the current conversation is running", () => {
  chatState.messages = [
    { id: "failed", role: "assistant", content: "", status: "failed", markdown: true, phases: [], events: [], assistantSteps: [] },
    { id: "stopped", role: "assistant", content: "", status: "cancelled", markdown: true, phases: [], events: [], assistantSteps: [
      { id: "s1", ordinal: 0, content: "", status: "running", is_final: false, tool_calls: [{ call_id: "c", name: "execute", batch_index: 0, status: "running" }] },
    ] },
  ];
  chatStub.isRunning = true;
  const { rerender } = render(<ChatView />);
  const buttons = screen.getAllByRole<HTMLButtonElement>("button", { name: "重新同步会话，核对结果" });
  expect(buttons).toHaveLength(2);
  for (const button of buttons) {
    expect(button.disabled).toBe(true);
    fireEvent.click(button);
  }
  expect(chatStub.reloadHistory).not.toHaveBeenCalled();
  chatStub.isRunning = false;
  rerender(<ChatView />);
  for (const button of screen.getAllByRole<HTMLButtonElement>("button", { name: "重新同步会话，核对结果" })) expect(button.disabled).toBe(false);
});


describe("navigation visibility", () => {
  it("keeps the draft and reading position while hidden", async () => {
    const view = render(<ChatView active />);
    await flush();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "保留的草稿" } });
    const history = screen.getByLabelText("聊天记录");
    Object.defineProperties(history, {
      scrollHeight: { configurable: true, value: 2000 },
      clientHeight: { configurable: true, value: 500 },
    });
    history.scrollTop = 300;
    fireEvent.scroll(history);
    view.rerender(<ChatView active={false} />);
    history.scrollTop = 0;
    fireEvent.scroll(history);
    view.rerender(<ChatView active />);
    await flush();
    expect(history.scrollTop).toBe(300);
    expect((screen.getByRole("textbox") as HTMLTextAreaElement).value).toBe("保留的草稿");
  });
});

it("preserves the mounted card while reloading history for the same conversation", async () => {
  chatState.messages = [{
    id: "reload", role: "assistant", content: "预览", status: "completed",
    markdown: true, events: [], assistantSteps: [], phases: [], artifacts: [],
    uiSpecs: [{
      version: 1, ui_id: "ui_12345678", title: "筛选", mode: "interactive",
      spec: { root: "x", state: { q: "" }, elements: {
        x: { type: "Input", props: { name: "query", label: "筛选条件", value: { $bindState: "/q" } } },
      } },
    }],
  }];
  const view = render(<ChatView />);
  const input = await screen.findByLabelText("筛选条件", {}, { timeout: 5000 });
  fireEvent.change(input, { target: { value: "华东" } });
  chatState.historyLoading = true;
  view.rerender(<ChatView />);
  chatState.historyLoading = false;
  chatState.messages = structuredClone(chatState.messages);
  view.rerender(<ChatView />);
  expect(screen.getByLabelText("筛选条件")).toBe(input);
  expect((input as HTMLInputElement).value).toBe("华东");
});
