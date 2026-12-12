import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { FailureNotice } from "../src/components/FailureNotice";
import type { GenUISpec } from "../src/genui/types";
import { buildAgentRun } from "../src/lib/agentRun";
import type { ChatMessage } from "../src/state/chatStream";
import type { AssistantStep, AssistantToolCall } from "../src/types/api";

afterEach(cleanup);

const sampleSpec: GenUISpec = {
  version: 1,
  ui_id: "ui_12345678",
  title: "示例卡片",
  mode: "display",
  spec: {
    root: "text",
    elements: {
      text: { type: "Text", props: { text: "ok" } },
    },
  },
};

function genuiStep(
  id: string,
  ordinal: number,
  toolCalls: AssistantToolCall[],
): AssistantStep {
  return {
    id,
    ordinal,
    status: "completed",
    is_final: false,
    content: "",
    tool_calls: toolCalls,
  };
}

function messageWithSteps(
  status: ChatMessage["status"],
  assistantSteps: AssistantStep[],
  errorCode?: string,
  uiSpecs?: GenUISpec[],
): ChatMessage {
  return {
    id: `m-${status}`,
    role: "assistant",
    status,
    errorCode,
    content: "",
    markdown: false,
    phases: [],
    events: [],
    assistantSteps,
    uiSpecs,
  };
}

function failedMessage(errorCode: string): ChatMessage {
  return {
    id: "m-fail",
    role: "assistant",
    status: "failed",
    errorCode,
    content: "",
    markdown: false,
    phases: [],
    events: [],
    assistantSteps: [],
  };
}

describe("FailureNotice error codes", () => {
  it("renders dedicated refusal copy without model settings prompt", () => {
    const msg = failedMessage("model_refusal");
    render(<FailureNotice message={msg} run={buildAgentRun(msg)} onSync={vi.fn()} />);
    expect(screen.getByText("模型拒绝了本次请求，请调整输入内容后重试。")).toBeTruthy();
    expect(screen.queryByText(/检查模型配置/)).toBeNull();
    expect(screen.queryByText(/助手执行失败/)).toBeNull();
  });

  it("renders dedicated anthropic message format error copy", () => {
    const msg = failedMessage("anthropic_message_format_error");
    render(<FailureNotice message={msg} run={buildAgentRun(msg)} onSync={vi.fn()} />);
    expect(
      screen.getByText("Anthropic 协议消息格式不兼容，请联系管理员排查或新建会话重试。"),
    ).toBeTruthy();
    expect(screen.queryByText(/检查模型配置/)).toBeNull();
    expect(screen.queryByText(/助手执行失败/)).toBeNull();
  });

  it("keeps model configuration hint for model_execution_failed", () => {
    const msg = failedMessage("model_execution_failed");
    render(<FailureNotice message={msg} run={buildAgentRun(msg)} onSync={vi.fn()} />);
    expect(screen.getByText("模型调用失败，请检查模型配置或更换可用模型。")).toBeTruthy();
  });
});

describe("FailureNotice follows the reply status", () => {
  it("hides the notice when the reply completed after a successful GenUI retry", () => {
    const msg = messageWithSteps("completed", [
      genuiStep("step-0", 0, [
        { call_id: "c-fail", name: "render_ui", batch_index: 0, status: "failed", error: "validation error" },
      ]),
      genuiStep("step-1", 1, [
        { call_id: "c-ok", name: "render_ui", batch_index: 0, status: "completed", ui_id: sampleSpec.ui_id },
      ]),
    ], undefined, [sampleSpec]);
    const { container } = render(<FailureNotice message={msg} run={buildAgentRun(msg)} onSync={vi.fn()} />);
    expect(container.firstChild).toBeNull();
  });

  it("hides the notice when the reply completed without an accepted GenUI card", () => {
    const msg = messageWithSteps("completed", [
      genuiStep("step-0", 0, [
        { call_id: "c-fail", name: "render_ui", batch_index: 0, status: "failed", error: "validation error" },
      ]),
    ]);
    render(<FailureNotice message={msg} run={buildAgentRun(msg)} onSync={vi.fn()} />);
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("hides the notice when the reply completed after a later tool failure", () => {
    const msg = messageWithSteps("completed", [
      genuiStep("step-0", 0, [
        { call_id: "c-ok", name: "render_ui", batch_index: 0, status: "completed", ui_id: sampleSpec.ui_id },
      ]),
      genuiStep("step-1", 1, [
        { call_id: "c-fail", name: "render_ui", batch_index: 0, status: "failed", error: "budget exceeded" },
      ]),
    ], undefined, [sampleSpec]);
    render(<FailureNotice message={msg} run={buildAgentRun(msg)} onSync={vi.fn()} />);
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("also hides the notice for non-GenUI failures when the reply completed", () => {
    const msg = messageWithSteps("completed", [
      genuiStep("step-0", 0, [
        { call_id: "c-search", name: "internet_search", batch_index: 0, status: "failed", error: "timeout" },
        { call_id: "c-genui-fail", name: "render_ui", batch_index: 1, status: "failed", error: "invalid" },
      ]),
      genuiStep("step-1", 1, [
        { call_id: "c-genui-ok", name: "render_ui", batch_index: 0, status: "completed", ui_id: sampleSpec.ui_id },
      ]),
    ], undefined, [sampleSpec]);
    render(<FailureNotice message={msg} run={buildAgentRun(msg)} onSync={vi.fn()} />);
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("still lists failed render_ui when message status is failed even if a later call accepted a card", () => {
    const msg = messageWithSteps("failed", [
      genuiStep("step-0", 0, [
        { call_id: "c-fail", name: "render_ui", batch_index: 0, status: "failed", error: "validation error" },
      ]),
      genuiStep("step-1", 1, [
        { call_id: "c-ok", name: "render_ui", batch_index: 0, status: "completed", ui_id: sampleSpec.ui_id },
      ]),
    ], undefined, [sampleSpec]);
    render(<FailureNotice message={msg} run={buildAgentRun(msg)} onSync={vi.fn()} />);
    expect(screen.getByText("部分工具执行失败，请检查下方工具结果与输入条件。")).toBeTruthy();
    const failedSection = screen.getByText(/失败的工具/).closest("details")!;
    expect(within(failedSection).getByText("生成可视化界面")).toBeTruthy();
  });

  it("offers history sync for a pending snapshot after a full reload", () => {
    const msg = messageWithSteps("pending", []);
    const onSync = vi.fn();
    render(<FailureNotice message={msg} run={buildAgentRun(msg)} onSync={onSync} />);
    fireEvent.click(screen.getByRole("button", { name: "重新同步会话，核对结果" }));
    expect(onSync).toHaveBeenCalledTimes(1);
    expect(screen.queryByText(/网络连接中断/)).toBeNull();
  });

  it("keeps the sync action when a disconnect leaves the result unconfirmed", () => {
    const msg = messageWithSteps("pending", [], "network_disconnected");
    const onSync = vi.fn();
    render(<FailureNotice message={msg} run={buildAgentRun(msg)} onSync={onSync} />);
    expect(screen.getByText("网络连接中断，执行结果尚未确认。")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "重新同步会话，核对结果" }));
    expect(onSync).toHaveBeenCalledTimes(1);
  });
});
