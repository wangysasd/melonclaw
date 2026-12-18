import { getConversationHistory } from "../api/client";

function waitForCommit(delay: number, signal: AbortSignal) {
  signal.throwIfAborted();
  return new Promise<void>((resolve, reject) => {
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", abort);
      resolve();
    }, delay);
    const abort = () => { clearTimeout(timer); reject(signal.reason); };
    signal.addEventListener("abort", abort, { once: true });
  });
}

/** 仅传输中断且已确认消息 ID 时短暂追平，耗尽后保留待确认状态和手动同步。 */
export async function readExecutionHistory(
  input: Parameters<typeof getConversationHistory>[0],
  signal: AbortSignal,
  interruptedId?: string,
) {
  let history = await getConversationHistory(input, signal);
  if (!interruptedId) return history;
  for (const delay of [250, 1000, 2500]) {
    const item = history.items.find(row => row.id === interruptedId);
    if (item && item.status !== "pending") return history;
    await waitForCommit(delay, signal);
    signal.throwIfAborted();
    history = await getConversationHistory(input, signal);
  }
  return history;
}
