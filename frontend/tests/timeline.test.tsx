import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { projectTimeline } from "../src/lib/timeline";
import type { DisplayEvent, MessageStatus } from "../src/types/api";
import { ToolTimeline } from "../src/components/ToolTimeline";

function buildTimeline(events: DisplayEvent[], status?: MessageStatus) {
  return projectTimeline(events, status).root;
}

describe("tool activity", () => {
  it("rejects ambiguous anonymous tool pairs without guessing a parent", () => {
    const nodes = buildTimeline([{ type: "tool_call", name: "search" }, { type: "tool_result", name: "search", content: "ok" }]);
    expect(nodes).toHaveLength(0);
  });
  it("counts unique subagent calls despite repeated progress events", () => {
    const nodes = buildTimeline([{ type: "subagent_started", subagent_id: "a" }, ...[1, 2].map(() => ({ type: "subagent_tool_call", subagent_id: "a", call_key: "k", name: "search" }))]);
    expect(nodes[0]).toMatchObject({ kind: "subagent", toolCount: 1 });
  });
  it("retains a completed child without manufacturing a task when its parent is missing", () => {
    const nodes = buildTimeline([
      {
        type: "subagent_started",
        subagent_id: "a",
        subagent_name: "general-purpose",
        parent_call_id: "call-task",
      },
      { type: "subagent_completed", subagent_id: "a", status: "completed" },
    ], "completed");
    expect(nodes[0]).toMatchObject({ kind: "subagent", id: "a", status: "completed" });
  });
  it("never keeps a tool spinning after the run pauses or ends without a result", () => {
    const events = [{ type: "tool_call", name: "execute", call_key: "a" }];
    expect(buildTimeline(events, "interrupted")[0].status).toBe("waiting");
    expect(buildTimeline(events, "failed")[0].status).toBe("unknown");
    expect(buildTimeline(events, "completed")[0].status).toBe("unknown");
  });
  it("keeps routine details collapsed and reveals failures", () => {
    const events = [{ type: "tool_call", name: "execute", call_key: "a", args: { command: "echo hello" } }];
    const { container, rerender } = render(<ToolTimeline timeline={buildTimeline(events)} />);
    expect(container.querySelector("details")?.open).toBe(false);
    rerender(<ToolTimeline timeline={buildTimeline([...events, { type: "tool_result", call_key: "a", status: "failed", content: "无法执行" }], "failed")} />);
    expect(container.querySelector("details")?.open).toBe(true);
    expect(screen.getByText("错误详情")).toBeTruthy();
  });

  it("uses the shared execution node for subagents and nested tools", () => {
    const events = [
      { type: "subagent_started", subagent_id: "a", subagent_name: "general-purpose", parent_call_id: "task-1" },
      { type: "subagent_text", subagent_id: "a", text: "子 Agent 输出" },
      { type: "subagent_tool_call", subagent_id: "a", call_key: "tool-1", name: "search" },
      { type: "subagent_tool_result", subagent_id: "a", call_key: "tool-1", name: "search", status: "completed", content: "ok" },
      { type: "subagent_completed", subagent_id: "a", status: "completed" },
    ];
    const { container } = render(<ToolTimeline timeline={buildTimeline(events, "completed")} />);

    expect(container.querySelector(".execution-node.agent-subagent")).not.toBeNull();
    expect(container.querySelector(".tool-card")).toBeNull();
    expect(container.querySelector(".subagent-card")).toBeNull();
    expect(container.querySelectorAll(".execution-node").length).toBe(2);
    expect(container.textContent).toContain("完成");
    expect(container.textContent).not.toContain("已完成");
  });
});
