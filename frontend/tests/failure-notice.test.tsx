import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { FailureNotice } from "../src/components/FailureNotice";
import { buildAgentRun } from "../src/lib/agentRun";
import type { ChatMessage } from "../src/state/chatStream";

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
