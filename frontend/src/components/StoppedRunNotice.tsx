import { RunDetails } from "./RunDetails";
import type { DisplayEvent } from "../types/api";
import type { AgentRun } from "../lib/agentRun";
import { stoppedRunSummary } from "../lib/runActivity";

export function StoppedRunNotice({ run, events, onSync, syncDisabled = false }: { run: AgentRun; events: DisplayEvent[]; onSync: () => void; syncDisabled?: boolean }) {
  const summary = stoppedRunSummary(run, events);
  return <div className="stopped-run-notice" role="status">
    <p>已停止生成。{summary.preserved.length
      ? `已保留：${summary.preserved.join("、")}。` : "尚未收到可保留的回复或工具结果。"}</p>
    <RunDetails title="已收到完成结果的工具调用" items={summary.completed} />
    <RunDetails title="已报告失败的工具调用" items={summary.failed} />
    <RunDetails title="结果待确认的工具调用" items={summary.unconfirmed} open />
    {summary.runningAgents > 0 ? <p>{summary.runningAgents} 个子 Agent 未收到结束确认。</p> : null}
    <p>停止生成不会撤销已执行的操作。未收到结果也不代表操作未执行。</p>
    {summary.unconfirmed.length || summary.runningAgents > 0
      ? <button type="button" onClick={onSync} disabled={syncDisabled}>重新同步会话，核对结果</button> : null}
  </div>;
}
