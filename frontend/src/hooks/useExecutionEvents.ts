import { useCallback, useEffect, useRef } from "react";
import { App as AntdApp } from "antd";

import type { StreamEvent } from "../types/api";
import { type ChatAction, type ChatState } from "../state/chatStream";

import type { UseChatStreamOptions } from "./useChatStream";
import type { MutableRefObject } from "react";
import type { SessionContextValue } from "../state/session";

export interface SendContext {
  epoch: number;
  conversationId: string;
  userId: string;
  projectId: string;
  modelId: string;
  skillId: string | null;
  draft: string;
  attachmentIds: string[];
  knowledgeBaseIds: string[];
  firstMessage?: boolean;
  assistantMessageId?: string;
  queued?: boolean;
  uiAction?: boolean;
  /** 本条流已消费到的 SSE 序号：只用于丢弃重复投递的帧。 */
  lastEventId?: number;
  onAccepted?: () => void;
}

interface EventContext {
  sessionRef: MutableRefObject<SessionContextValue>;
  chatStateRef: MutableRefObject<ChatState>;
  dispatchFor: (id: string, action: ChatAction) => void;
  matchesContext: (context: SendContext) => boolean;
  othersRunning: (id: string) => boolean;
  requestHistoryReload: () => void;
  scroll: UseChatStreamOptions["scroll"];
}

export function useExecutionEvents({
  sessionRef, chatStateRef, dispatchFor, matchesContext, othersRunning, requestHistoryReload, scroll,
}: EventContext) {
  const { message } = AntdApp.useApp();
  const pendingDeltasRef = useRef(new Map<string, ChatAction[]>());
  const deltaFrameRef = useRef<number | null>(null);

  const flushTextDeltas = useCallback((conversationId?: string): void => {
    const pending = pendingDeltasRef.current;
    const ids = conversationId ? [conversationId] : [...pending.keys()];
    for (const id of ids) {
      const actions = pending.get(id);
      if (!actions?.length) continue;
      pending.delete(id);
      dispatchFor(id, { type: "batch", actions });
    }
  }, [dispatchFor]);

  const queueTextDelta = useCallback((conversationId: string, messageId: string, stepId: string, delta: string, contentKind: "text" | "reasoning" = "text"): void => {
    const pending = pendingDeltasRef.current;
    const actions = pending.get(conversationId) ?? [];
    const previous = actions.at(-1);
    if (previous?.type === "assistantTextDelta" && previous.messageId === messageId && previous.stepId === stepId && previous.contentKind === contentKind) {
      actions[actions.length - 1] = { ...previous, delta: previous.delta + delta };
    } else {
      actions.push({ type: "assistantTextDelta", messageId, stepId, delta, contentKind });
    }
    pending.set(conversationId, actions);
    if (deltaFrameRef.current === null) {
      deltaFrameRef.current = requestAnimationFrame(() => {
        deltaFrameRef.current = null;
        flushTextDeltas();
      });
    }
  }, [flushTextDeltas]);

  useEffect(() => () => {
    if (deltaFrameRef.current !== null) cancelAnimationFrame(deltaFrameRef.current);
    pendingDeltasRef.current.clear();
  }, []);

  const appendStreamText = useCallback((conversationId: string, text: string): boolean => {
    if (!text) return false;
    dispatchFor(conversationId, { type: "text", text });
    return true;
  }, [dispatchFor]);

  const handleEvent = useCallback(
    (event: StreamEvent, context: SendContext, eventId?: number): void => {
      const conversationId = context.conversationId;
      const viewing = matchesContext(context);
      if (eventId !== undefined) {
        // 服务端帧序号在单条流内单调递增：重复或乱序帧直接丢弃，
        // 不能按文本内容去重（相同文本可能是模型真实重复输出）。
        if (context.lastEventId !== undefined && eventId <= context.lastEventId) return;
        context.lastEventId = eventId;
      }
      if (event.type !== "assistant_text_delta") flushTextDeltas(conversationId);
      if (event.execution_snapshot && context.assistantMessageId) {
        dispatchFor(conversationId, { type: "snapshot", messageId: context.assistantMessageId,
          snapshot: event.execution_snapshot, uiSpecs: event.ui_specs, duration: event.execution_duration_ms });
      }
      const follow = viewing && scroll.isNearBottom();
      switch (event.type) {
        case "run_activity":
          dispatchFor(conversationId, { type: "runActivity", activity: event });
          break;
        case "run_phase":
          dispatchFor(conversationId, { type: "runPhase", phase: event.phase });
          if (viewing) sessionRef.current.setRunStatus(event.phase);
          break;
        case "message_started":
          if (context.queued || (viewing && context.epoch === (sessionRef.current.getCurrentContext?.() ?? sessionRef.current).epoch)) context.onAccepted?.();
          context.onAccepted = undefined;
          if (context.firstMessage) {
            sessionRef.current.markConversationStarted(conversationId, context.projectId);
            context.firstMessage = false;
          }
          dispatchFor(conversationId, {
            type: "messageStarted",
            taskContext: event.task_context,
            assistantMessageId: event.message_id,
            userMessageId: event.user_message_id,
            resuming: event.resuming,
            model: event.model,
            attachments: event.attachments,
            userContent: event.user_content,
            preparationDurationMs: event.preparation_duration_ms,
          });
          break;
        case "text":
          dispatchFor(conversationId, { type: "runPhase", phase: "responding" });
          if (appendStreamText(conversationId, event.text)) {
            if (viewing) sessionRef.current.setRunStatus("responding");
          }
          break;
        case "assistant_step_started":
          dispatchFor(conversationId, {
            type: "assistantStepStarted",
            messageId: event.message_id,
            step: event.step,
          });
          break;
        case "assistant_text_delta":
          queueTextDelta(conversationId, event.message_id, event.step_id, event.delta, event.content_kind);
          if (viewing) sessionRef.current.setRunStatus(event.content_kind === "reasoning" ? "thinking" : "responding");
          break;
        case "assistant_tool_call":
          dispatchFor(conversationId, {
            type: "assistantToolCall",
            messageId: event.message_id,
            stepId: event.step_id,
            call: event.call,
          });
          if (viewing) sessionRef.current.setRunStatus("processing");
          break;
        case "assistant_tool_result":
          if (["confirm_skill_install", "confirm_skill_batch"].includes(event.result.name) && context.userId === sessionRef.current.userId) {
            void sessionRef.current.refreshSkills();
          }
          dispatchFor(conversationId, {
            type: "assistantToolResult",
            messageId: event.message_id,
            stepId: event.step_id,
            callId: event.call_id,
            result: event.result,
          });
          if (viewing) sessionRef.current.setRunStatus("processing");
          break;
        case "assistant_ui_spec":
          dispatchFor(conversationId, {
            type: "assistantUiSpec",
            messageId: event.message_id,
            uiSpec: event.ui_spec,
          });
          break;
        case "assistant_step_completed":
          dispatchFor(conversationId, {
            type: "assistantStepCompleted",
            messageId: event.message_id,
            stepId: event.step_id,
            content: event.content,
            toolCalls: event.tool_calls,
            contentBlocks: event.content_blocks,
            status: event.status,
          });
          break;
        case "completed":
          sessionRef.current.markConversationIdle?.(conversationId);
          if (viewing) {
            if (!othersRunning(conversationId)) sessionRef.current.setBusy(false);
            sessionRef.current.setRunStatus(null);
          }
          dispatchFor(conversationId, { type: "approvalCleared" });
          dispatchFor(conversationId, {
            type: "completed",
            messageId: event.message_id,
            content: event.content,
            steps: event.execution_snapshot.steps,
            uiSpecs: event.ui_specs,
            artifacts: event.artifacts,
            executionDurationMs: event.execution_duration_ms,
            timings: event.execution_snapshot.timings,
          });
          break;
        case "message_status":
          dispatchFor(conversationId, {
            type: "messageStatus",
            messageId: event.message_id,
            status: event.status,
            errorCode: event.error_code,
          });
          sessionRef.current.markConversationIdle?.(conversationId);
          if (viewing) {
            if (event.status === "pending") {
              message.error("该请求正在进行中，请稍候刷新会话。");
              dispatchFor(conversationId, { type: "historyFailed", conversationId, error: "该请求仍在进行中。请稍后重新同步会话，确认结果后再发送新消息。" });
            }
            if (!othersRunning(conversationId)) sessionRef.current.setBusy(false);
            sessionRef.current.setRunStatus(
              event.status === "interrupted"
                ? "waiting"
                : event.status === "failed"
                  ? "failed"
                  : null,
            );
          }
          break;
        case "approval_required":
          if (viewing) {
            sessionRef.current.setBusy(true);
            sessionRef.current.setRunStatus("waiting");
          }
          dispatchFor(conversationId, { type: "runPhase", phase: "waiting" });
          dispatchFor(conversationId, { type: "approvalRequired", request: event.request });
          break;
        case "user_input_required":
          if (viewing) {
            sessionRef.current.setBusy(true);
            sessionRef.current.setRunStatus("waiting");
          }
          dispatchFor(conversationId, { type: "runPhase", phase: "waiting" });
          dispatchFor(conversationId, { type: "userInputRequired", request: event.request });
          break;
        case "user_input_accepted":
          if (viewing) {
            sessionRef.current.setBusy(true);
            sessionRef.current.setRunStatus("processing");
          }
          dispatchFor(conversationId, { type: "userInputAccepted" });
          break;
        case "done":
          if (viewing) {
            if (!othersRunning(conversationId)) sessionRef.current.setBusy(false);
            void sessionRef.current.refreshConversations();
            // 回执型响应（同幂等键重试）背后没有继续执行：如果不回到服务端对账，
            // 用户只会看到卡片消失、然后什么都没发生。
            if (event.terminal_reason === "already_accepted") requestHistoryReload();
          } else {
            void sessionRef.current.refreshConversations();
          }
          break;
        case "error": {
          sessionRef.current.markConversationIdle?.(conversationId);
          const provisional = chatStateRef.current.messages.find((item) => item.id === event.message_id);
          if (viewing && (event.error_code === "assistant_snapshot_save_failed"
            || Boolean(provisional?.uiSpecs?.length))) {
            requestHistoryReload();
          }
          dispatchFor(conversationId, {
            type: "streamFailed",
            messageId: event.message_id,
            errorCode: event.error_code,
            error: event.message || "助手运行失败。请检查会话状态后重试。",
          });
          if (viewing) {
            if (!othersRunning(conversationId)) sessionRef.current.setBusy(false);
            sessionRef.current.setRunStatus("failed");
            message.error(event.message || "助手运行失败。请重试。");
          }
          break;
        }
        case "model_usage":
        case "context_usage":
          dispatchFor(conversationId, { type: "displayEvent", event: { ...event } });
          break;
        case "tool_call":
        case "tool_result":
        case "subagent_started":
        case "subagent_text":
        case "subagent_tool_call":
        case "subagent_tool_result":
        case "subagent_completed":
        case "subagent_failed":
          if (viewing) sessionRef.current.setRunStatus("processing");
          dispatchFor(conversationId, { type: "displayEvent", event: { ...event } });
          break;
        default:
          break;
      }
      if (follow) {
        scroll.scrollToBottom();
      }
    },
    [sessionRef, chatStateRef, appendStreamText, dispatchFor, flushTextDeltas, matchesContext, message, othersRunning, queueTextDelta, requestHistoryReload, scroll],
  );

  return { handleEvent, flushTextDeltas };
}
