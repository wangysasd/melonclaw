import { memo, useState, type ReactNode } from "react";

import { ExecutionNode } from "./ExecutionNode";
import { Icon } from "./Icon";
import { hasFailure, type TimelineEntry } from "../lib/timeline";
import { toolSummary } from "../lib/toolDisplay";

type ToolNode = Extract<TimelineEntry, { kind: "tool" }>;
type SubagentNode = Extract<TimelineEntry, { kind: "subagent" }>;
type SubagentStatus = SubagentNode["status"];
type ToolStatus = ToolNode["status"];

const TOOL_STATUS_LABELS: Record<ToolStatus, string> = {
  started: "处理中",
  completed: "完成",
  failed: "失败",
  waiting: "已暂停，等待确认",
  unknown: "未收到执行结果",
};

const SUBAGENT_STATUS_LABELS: Record<SubagentStatus, string> = {
  running: "处理中",
  completed: "完成",
  failed: "失败",
  waiting: "已暂停，等待确认",
  unknown: "未收到执行结果",
};

function nodeStatusIcon(status: ToolStatus | SubagentStatus) {
  if (status === "completed") return "circle-check" as const;
  if (status === "failed" || status === "unknown") return "circle-alert" as const;
  if (status === "waiting") return "shield-check" as const;
  return "loader-circle" as const;
}

function ToolCard({ tool }: { tool: ToolNode }) {
  const [expanded, setExpanded] = useState<{ status: ToolStatus; open: boolean } | null>(null);
  const open = expanded?.status === tool.status ? expanded.open : hasFailure(tool);

  return (
    <ExecutionNode
      className={[
        "agent-tool",
        "execution-node",
        tool.status === "completed" ? "is-complete" : "",
        tool.status === "failed" ? "is-failed" : "",
      ]
        .filter(Boolean)
        .join(" ")}
      open={open}
      detailsClassName="agent-tool-details"
      onToggle={(event) => setExpanded({ status: tool.status, open: event.currentTarget.open })}
      icon={tool.name === "task" ? "list-checks" : "file-text"}
      title={toolSummary(tool.name)}
      subtitle={tool.name}
      status={
        <>
          <Icon
            name={nodeStatusIcon(tool.status)}
            size={14}
            className={tool.status === "started" ? "mc-icon-spin" : undefined}
          />
          <span>{TOOL_STATUS_LABELS[tool.status]}</span>
        </>
      }
    >
        {tool.args !== undefined && <><div className="agent-tool-detail-label">输入参数</div><pre>{tool.args}</pre></>}
        {tool.output !== undefined && (
          <><div className="agent-tool-detail-label">{tool.status === "failed" ? "错误详情" : "执行结果"}</div><pre>{tool.output}</pre></>
        )}
        {tool.children.length > 0 && (
          <div className="agent-tool-children">
            {tool.children.map((child) => (
              <TimelineEntryView key={child.kind === "tool" ? child.key : child.id} entry={child} />
            ))}
          </div>
        )}
    </ExecutionNode>
  );
}

function SubagentCard({ node }: { node: SubagentNode }) {
  const [expanded, setExpanded] = useState<{ status: SubagentStatus; open: boolean } | null>(null);
  const open = expanded?.status === node.status ? expanded.open : hasFailure(node);

  const failed = node.status === "failed";

  return (
    <ExecutionNode
      className={["agent-tool", "execution-node", "agent-subagent", failed ? "is-failed" : ""]
        .filter(Boolean)
        .join(" ")}
      open={open}
      detailsClassName="agent-tool-details"
      onToggle={(event) => setExpanded({ status: node.status, open: event.currentTarget.open })}
      icon="list-checks"
      iconClassName="agent-subagent-icon"
      title={node.name}
      subtitle={`${node.toolCount} 个工具`}
      status={
        <>
          <Icon
            name={nodeStatusIcon(node.status)}
            size={14}
            className={node.status === "running" ? "mc-icon-spin" : undefined}
          />
          <span>{SUBAGENT_STATUS_LABELS[node.status]}</span>
        </>
      }
    >
        {node.text ? <div className="subagent-output">{node.text}</div> : null}
        {node.tools.length > 0 && (
          <div className="agent-tool-children">
            {node.tools.map((tool) => (
              <ToolCard key={tool.key} tool={tool} />
            ))}
          </div>
        )}
    </ExecutionNode>
  );
}

function TimelineEntryView({ entry }: { entry: TimelineEntry }): ReactNode {
  return entry.kind === "tool" ? (
    <ToolCard tool={entry} />
  ) : (
    <SubagentCard node={entry} />
  );
}

export const ToolTimeline = memo(function ToolTimeline({ timeline }: { timeline: TimelineEntry[] }) {
  if (timeline.length === 0) return null;
  return (
    <div className="message-tools" aria-label="工具活动">
      <div className="agent-tool-detail-label execution-activity-label">工具活动 · {timeline.length} 项</div>
      <div className="execution-activity-list">
        {timeline.map((entry) => (
          <TimelineEntryView key={entry.kind === "tool" ? entry.key : entry.id} entry={entry} />
        ))}
      </div>
    </div>
  );
});
