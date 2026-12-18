import type { DisplayEvent, MessageStatus } from "../types/api";

function formatToolValue(value: unknown, fallback = "{}"): string {
  if (value === undefined || value === null || value === "") return fallback;
  if (typeof value === "string") return value;
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

type ToolStatus = "started" | "completed" | "failed" | "waiting" | "unknown";
type SubagentStatus = "running" | "completed" | "failed" | "waiting" | "unknown";

interface ToolNode {
  kind: "tool";
  key: string;
  name: string;
  args?: string;
  output?: string;
  status: ToolStatus;
  children: TimelineEntry[];
}

interface SubagentNode {
  kind: "subagent";
  id: string;
  name: string;
  text: string;
  toolCount: number;
  status: SubagentStatus;
  tools: ToolNode[];
}

export type TimelineEntry = ToolNode | SubagentNode;

export function hasFailure(entry: TimelineEntry): boolean {
  return entry.status === "failed" || (entry.kind === "tool" ? entry.children : entry.tools).some(hasFailure);
}

function normalizeToolStatus(status: unknown): ToolStatus {
  if (status === "failed") return "failed";
  if (status === "completed") return "completed";
  if (status === "waiting" || status === "interrupted") return "waiting";
  return "started";
}

/** Build all observed nodes before resolving links. Children can finish before their parent is declared. */
export function projectTimeline(events: DisplayEvent[], messageStatus?: MessageStatus | "streaming" | null,
  rootCalls: readonly string[] = []) {
  const attachments = new Map<string, TimelineEntry[]>();
  const links = new Map<string, { scope: string; call: string }>();
  const root: TimelineEntry[] = [];
  const toolMap = new Map<string, ToolNode>();
  const subagentMap = new Map<string, SubagentNode>();
  const eventKey = (event: DisplayEvent) =>
    JSON.stringify([event.subagent_id ?? "", event.call_id ?? event.call_key]);

  const appendRoot = (entry: TimelineEntry) => {
    if (!root.includes(entry)) root.push(entry);
  };

  const ensureTool = (
    key: string,
    name: unknown,
    status: unknown,
  ): ToolNode => {
    let tool = toolMap.get(key);
    if (!tool) {
      tool = {
        kind: "tool",
        key,
        name: String(name || "unknown"),
        status: normalizeToolStatus(status),
        children: [],
      };
      toolMap.set(key, tool);
    }
    return tool;
  };

  const ensureSubagent = (event: DisplayEvent): SubagentNode | null => {
    const id = String(event.subagent_id ?? "");
    if (!id) return null;
    if (event.parent_call_id) links.set(id, {
      scope: String(event.parent_subagent_id ?? ""), call: String(event.parent_call_id),
    });
    const existing = subagentMap.get(id);
    if (existing) return existing;
    const node: SubagentNode = {
      kind: "subagent",
      id,
      name: String(event.subagent_name || "general-purpose"),
      text: "",
      toolCount: 0,
      status: "running",
      tools: [],
    };
    subagentMap.set(id, node);
    return node;
  };

  for (const event of events) {
    switch (event.type) {
      case "tool_call": {
        if (!event.call_id && !event.call_key) break;
        const key = eventKey(event);
        const tool = ensureTool(key, event.name, event.status);
        appendRoot(tool);
        if (event.name) tool.name = String(event.name);
        if (event.args !== undefined) {
          tool.args = formatToolValue(event.args);
        }
        tool.status = normalizeToolStatus(event.status);
        break;
      }
      case "tool_result": {
        if (!event.call_id && !event.call_key) break;
        const key = eventKey(event);
        const tool = ensureTool(key, event.name, "started");
        appendRoot(tool);
        tool.status = event.status === "failed" ? "failed" : event.status === "waiting" ? "waiting" : "completed";
        tool.output = formatToolValue(event.content, "<无文本输出>");
        break;
      }
      case "subagent_started": {
        ensureSubagent(event);
        break;
      }
      case "subagent_text": {
        const node = ensureSubagent(event);
        if (node) node.text += String(event.text || "");
        break;
      }
      case "subagent_tool_call": {
        const node = ensureSubagent(event);
        if (!node) break;
        if (!event.call_id && !event.call_key) break;
        const key = eventKey(event);
        const tool = ensureTool(key, event.name, event.status);
        if (!node.tools.includes(tool)) node.tools.push(tool);
        if (event.name) tool.name = String(event.name);
        if (event.args !== undefined) {
          tool.args = formatToolValue(event.args);
        }
        tool.status = normalizeToolStatus(event.status);
        node.toolCount = node.tools.length;
        break;
      }
      case "subagent_tool_result": {
        const node = ensureSubagent(event);
        if (!node) break;
        if (!event.call_id && !event.call_key) break;
        const key = eventKey(event);
        const tool = ensureTool(key, event.name, "started");
        if (!node.tools.includes(tool)) node.tools.push(tool);
        tool.status = event.status === "failed" ? "failed" : event.status === "waiting" ? "waiting" : "completed";
        tool.output = formatToolValue(event.content, "<无文本输出>");
        node.toolCount = node.tools.length;
        break;
      }
      case "subagent_completed": {
        const node = ensureSubagent(event);
        if (node) node.status = "completed";
        break;
      }
      case "subagent_failed": {
        const node = ensureSubagent(event);
        if (node) {
          node.status = "failed";
          if (event.error && !node.text) node.text = String(event.error);
        }
        break;
      }
      default:
        break;
    }
  }
  for (const [id, node] of subagentMap) {
    const link = links.get(id);
    if (link && !link.scope && rootCalls.includes(link.call)) {
      const children = attachments.get(link.call) ?? [];
      children.push(node);
      attachments.set(link.call, children);
      continue;
    }
    const parent = link && toolMap.get(JSON.stringify([link.scope, link.call]));
    // A truncated run can end before a real parent call exists. Keep its child visible.
    if (parent) parent.children.push(node);
    else appendRoot(node);
  }
  const inactive = messageStatus === "interrupted" ? "waiting" :
    messageStatus === "failed" || messageStatus === "cancelled" || messageStatus === "completed" || messageStatus === "pending" ? "unknown" : null;
  if (inactive) {
    for (const tool of toolMap.values()) if (tool.status === "started") tool.status = inactive;
    for (const node of subagentMap.values()) if (node.status === "running") node.status = inactive;
  }
  return { root, attachments };
}
