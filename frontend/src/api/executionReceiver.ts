import type { ExecutionFrame, StreamEvent } from "../types/api";
import { ApiError } from "./client";

/** One receiver per HTTP response. SSE id includes receipts. sequence only counts execution frames. */
export function executionReceiver(path: string, emit: (event: StreamEvent, id?: number) => void) {
  const expected = path.match(/\/conversations\/([^/]+)\//)?.[1];
  let binding: ExecutionFrame | undefined;
  const ids = new Set<string>();
  let through = 0;
  let terminal = false;
  let closed = false;
  let lastId = 0;
  const invalid = () => new ApiError(0, "执行事件不连续，请重新同步会话。", "execution_gap");
  return (value: unknown, id?: number) => {
    if (closed || (id !== undefined && id <= lastId)) return;
    if (id !== undefined) lastId = id;
    if (!value || typeof value !== "object" || !("type" in value)) throw invalid();
    if (value.type === "done") {
      closed = true;
      emit(value as StreamEvent, id);
      return;
    }
    if (terminal) return;
    if (value.type === "user_input_accepted" || value.type === "error") {
      emit(value as StreamEvent, id);
      return;
    }
    if (value.type !== "execution") throw invalid();
    const frame = value as ExecutionFrame;
    const event = frame.payload;
    if (!frame.event_id || !frame.run_id || !frame.message_id || !frame.conversation_id
      || !Number.isSafeInteger(frame.sequence) || frame.sequence < 1 || !event || frame.kind !== event.type
      || (expected && frame.conversation_id !== decodeURIComponent(expected))
      || ("message_id" in event && event.message_id && event.message_id !== frame.message_id)
      || ("conversation_id" in event && event.conversation_id !== frame.conversation_id)
      || ("request" in event && event.request?.assistant_message_id !== frame.message_id)) throw invalid();
    binding ??= frame;
    if (frame.run_id !== binding.run_id || frame.message_id !== binding.message_id
      || frame.conversation_id !== binding.conversation_id) throw invalid();
    if (frame.sequence <= through) return;
    if (ids.has(frame.event_id)) throw invalid();
    const snapshot = event.execution_snapshot;
    const replay = "replayed" in event && event.replayed;
    if (event.type === "completed" && (!snapshot?.steps || !snapshot.observations)) throw invalid();
    if (snapshot?.run_id && !replay && event.type !== "error"
      && (snapshot.run_id !== frame.run_id || snapshot.through !== frame.sequence - 1)) throw invalid();
    if (frame.sequence !== through + 1 && !(snapshot?.run_id === frame.run_id
      && snapshot.through === frame.sequence - 1)) throw invalid();
    ids.add(frame.event_id);
    through = frame.sequence;
    terminal = ["completed", "approval_required", "user_input_required", "error", "message_status"].includes(event.type);
    emit(event, id);
  };
}
