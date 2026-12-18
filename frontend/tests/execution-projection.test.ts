import fs from "node:fs";
import { expect, it, vi } from "vitest";
import { executionReceiver } from "../src/api/executionReceiver";
import { projectTimeline } from "../src/lib/timeline";
import { historyMessage } from "../src/state/chatStream";
import { buildAgentRun } from "../src/lib/agentRun";

const read = (phase: number) => JSON.parse(fs.readFileSync(`../tests/fixtures/phase${phase}-execution.json`, "utf8"));
const input = read(4);
const expected = read(5);
function frame(seq: number) {
  const payload = seq === 15 ? { ...expected.history, type: "completed", message_id: "a1" } : input.live[seq - 1];
  return { type: "execution", conversation_id: "c1", message_id: "a1", run_id: "run",
    event_id: expected.event_ids[seq - 1], sequence: seq, kind: payload.type, payload };
}

it("uses the real parent and preserves ordinal and child identity on authoritative catch-up", () => {
  const emit = vi.fn();
  const accept = executionReceiver("/api/conversations/c1/messages", emit);
  accept(frame(1), 1);
  accept(frame(1), 2);
  accept(frame(2), 3);
  accept(frame(3), 4);
  accept(frame(15), 5);
  accept(frame(4), 6);
  accept({type: "done"}, 7);
  accept({type: "done"}, 8);
  expect(emit.mock.calls.map(([e]) => e.type)).toEqual(["message_started", "assistant_step_started", "subagent_started", "completed", "done"]);
  const message = historyMessage(expected.history, false);
  const run = buildAgentRun(message);
  const tools = run.steps.filter(step => step.type === "tool_call");
  const tree = projectTimeline(message.observations, message.status, tools.map(tool => tool.toolCallId));
  expect(tree.root).toEqual([]);
  expect(tools.map(tool => [tool.stepId, tool.toolCallId, tree.attachments.get(tool.toolCallId)?.[0]?.id ?? null])).toEqual(expected.parents);
  expect(tree.attachments.get("lookup")).toMatchObject([{ status: "completed", text: "已查阅" }]);
});

it.each(["gap", "message", "run", "conversation"])("rejects a mismatched %s before rendering", kind => {
  const emit = vi.fn();
  const accept = executionReceiver("/api/conversations/c1/messages", emit);
  accept(frame(1));
  expect(() => accept(kind === "gap" ? frame(3) : { ...frame(2), [kind + "_id"]: "other" })).toThrow("不连续");
  expect(emit).toHaveBeenCalledTimes(1);
});

it("binds nested calls to their scope even if a sibling has the same call id", () => {
  const tree = projectTimeline([
    { type: "subagent_started", subagent_id: "inner", parent_call_id: "same", parent_subagent_id: "b" },
    { type: "subagent_tool_call", subagent_id: "a", call_id: "same", name: "task" },
    { type: "subagent_tool_call", subagent_id: "b", call_id: "same", name: "task" },
  ]);
  expect(tree.root).toMatchObject([{ id:"a", tools:[{ children: [] }] }, { id:"b", tools:[{ children:[{ id:"inner" }] }] }]);
});

it("does not apply the same event ID at two sequence positions", () => {
  const emit = vi.fn();
  const accept = executionReceiver("/api/conversations/c1/messages", emit);
  accept(frame(1));
  expect(() => accept({ ...frame(2), event_id: frame(1).event_id })).toThrow("不连续");
  expect(emit).toHaveBeenCalledOnce();
});
