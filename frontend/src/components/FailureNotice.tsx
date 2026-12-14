import { RunDetails } from "./RunDetails";
import type { ChatMessage } from "../state/chatStream";
import type { AgentRun } from "../lib/agentRun";
import { stoppedRunSummary } from "../lib/runActivity";

export function FailureNotice({ message, run, onSync, syncDisabled = false }: { message: ChatMessage; run: AgentRun; onSync: () => void; syncDisabled?: boolean }) {
  const failed = message.status === "failed";
  const network = message.errorCode === "network_disconnected";
  if (run.status === "unconfirmed" && !network && !message.taskContext?.task_run) {
    return <div className="stopped-run-notice">
      <button type="button" onClick={onSync} disabled={syncDisabled}>重新同步会话，核对结果</button>
    </div>;
  }
  if (message.status === "completed" || (!failed && !network)) return null;

  const summary = stoppedRunSummary(run, message.observations);
  const model = message.errorCode === "model_execution_failed";
  const refusal = message.errorCode === "model_refusal";
  const anthropicFormat = message.errorCode === "anthropic_message_format_error";
  const noticeText = network
    ? "网络连接中断，执行结果尚未确认。"
    : refusal
      ? "模型拒绝了本次请求，请调整输入内容后重试。"
      : anthropicFormat
        ? "Anthropic 协议消息格式不兼容，请联系管理员排查或新建会话重试。"
        : model
          ? "模型调用失败，请检查模型配置或更换可用模型。"
          : summary.failed.length || message.errorCode === "tool_execution_failed"
            ? "部分工具执行失败，请检查下方工具结果与输入条件。"
            : "助手执行失败，请先核对会话状态。";
  return <div className="stopped-run-notice" role="status">
    <p>{noticeText}</p>
    {failed ? <p>本次回复未完成，当前显示已接收的内容。</p> : null}
    <RunDetails title="失败的工具" items={summary.failed} open />
    <RunDetails title="已完成的工具" items={summary.completed} />
    <RunDetails title="结果待确认的工具" items={summary.unconfirmed} open />
    <p>失败或断线不会撤销已执行的操作。请核对结果后，在新消息中说明还需要完成的部分；系统不会重跑整轮。</p>
    <button type="button" onClick={onSync} disabled={syncDisabled}>重新同步会话，核对结果</button>
  </div>;
}
