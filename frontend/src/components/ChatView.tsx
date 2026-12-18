import { MessageBubble } from "./MessageBubble";
import { useWorkspaceControls } from "../state/workspaceControls";
import type { SubmitUIAction } from "../genui/types";
import { Spin, Tooltip } from "antd";
import { useCallback, useLayoutEffect, useEffect, useMemo, useRef, useState } from "react";

import { Icon } from "./Icon";
import { Composer } from "./Composer";
import { ApprovalPanel } from "./ApprovalPanel";
import { UserQuestionPanel } from "./UserQuestionPanel";
import { KnowledgeCitationProvider } from "./KnowledgeCitationProvider";
import { ArtifactWorkspace, ArtifactTrigger } from "./ArtifactWorkspace";
import { useUnreadChat } from "../hooks/useUnreadChat";
import { useChatStream } from "../hooks/useChatStream";
import { copyText } from "../lib/clipboard";
import { stopReadAloud } from "../lib/readAloud";
import { useUserQuestionExpired } from "../lib/userQuestionExpiry";
import { useSession } from "../state/session";
import type { AttachmentSummary, PendingApproval, SkillOption, UserQuestionRequest } from "../types/api";

/** 审批面板重挂载 key：interrupt ID 组合变化时重置面板内部表单状态。 */
function approvalKey(approval: PendingApproval): string {
  const binding = `${approval.approval_batch_id}:${approval.assistant_message_id}`;
  return `${binding}:${approval.interrupts.map((item) => item.id).join(",")}`;
}

/**
 * 问题卡片重挂载 key：interaction ID 或题目变化时重置卡片内部表单状态。
 *
 * 只认 interaction_id 不够：助手连续提问时账本可能被复用，题目换了但 ID 不变，
 * 卡片不重建就会把上一道题的选择留给下一道题。
 */
function questionKey(question: UserQuestionRequest): string {
  const digest = question.questions
    .map((item) => `${item.id}:${item.question}`)
    .join(",");
  return `${question.interaction_id}:${digest}`;
}

interface ChatViewProps {
  active?: boolean;
  onOpenProjectDialog?: () => void;
  /** 打开拓展页的模型供应商 TAB。 */
  onOpenModelSettings?: () => void;
  initialSkill?: SkillOption | null;
  onInitialSkillApplied?: () => void;
}

export function ChatView({
  active = true,
  onOpenProjectDialog,
  onOpenModelSettings,
  initialSkill = null,
  onInitialSkillApplied,
}: ChatViewProps = {}) {
  const session = useSession();
  const scrollRef = useRef<HTMLDivElement>(null);
  const [draft, setDraft] = useState("");
  const [awayFromBottom, setAwayFromBottom] = useState(false);
  const scrollFrame = useRef<number | null>(null);
  const visibility = useRef({ active, awayFromBottom });
  visibility.current = { active, awayFromBottom };
  const readingPosition = useRef(0);
  const approvalRef = useRef<HTMLDivElement>(null);

  const scroll = useMemo(
    () => ({
      isNearBottom: () => {
        if (!visibility.current.active) return !visibility.current.awayFromBottom;
        const element = scrollRef.current;
        if (!element) return true;
        return (
          element.scrollHeight - element.scrollTop - element.clientHeight < 96
        );
      },
      scrollToBottom: (smooth = false) => {
        if (scrollFrame.current !== null) cancelAnimationFrame(scrollFrame.current);
        scrollFrame.current = requestAnimationFrame(() => {
          scrollFrame.current = null;
          const element = scrollRef.current;
          if (!element || !visibility.current.active) return;
          element.scrollTo({
            top: element.scrollHeight,
            behavior: smooth && !window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "smooth" : "auto",
          });
        });
      },
    }),
    [],
  );

  const [queueDrag, setQueueDrag] = useState<{ source: string; target?: string } | null>(null);
  const chat = useChatStream({ scroll, active });
  const chatContextKey = `${session.userId}:${session.projectId}:${session.conversationId ?? "new"}`;
  useEffect(() => () => {
    stopReadAloud();
  }, [chatContextKey]);
  useEffect(() => {
    if (!active) stopReadAloud();
  }, [active]);
  const unread = useUnreadChat(chat.state.messages, chatContextKey, awayFromBottom, chat.state.historyLoading);
  const userQuestionExpired = useUserQuestionExpired(
    chat.state.userQuestion?.expires_at,
  );

  useEffect(() => () => {
    if (scrollFrame.current !== null) cancelAnimationFrame(scrollFrame.current);
  }, []);
  // 切换会话即换一张“白纸”：旧会话没发出去的草稿不能带到新会话，否则新建
  // 会话看起来和没点一样（同样的欢迎页 + 同样的输入框文字）。失败回填走
  // restoreDraft（只在输入框为空时生效），切会话时旧会话的回填已无意义，一并丢弃。
  useEffect(() => {
    // 首次发送或附件暂存会先拿到会话 ID，此时输入框仍属于同一张空白页。
    if (session.conversationId && session.conversationId === session.draftConversationId) return;
    setDraft("");
    chat.clearRestoreDraft();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chatContextKey]);
  useEffect(() => {
    setAwayFromBottom(false);
    readingPosition.current = 0;
  }, [chatContextKey]);
  useEffect(() => {
    if (!chat.state.historyLoading) scroll.scrollToBottom();
  }, [chat.state.conversationId, chat.state.historyLoading, scroll]);

  useEffect(() => {
    if (!active) return;
    if (visibility.current.awayFromBottom) {
      if (scrollRef.current) scrollRef.current.scrollTop = readingPosition.current;
    } else scroll.scrollToBottom();
  }, [active, scroll]);

  // 失败回滚：仅当输入框为空时回填草稿（对齐旧 restoreDraft）。
  useEffect(() => {
    if (!chat.state.restoreDraft) return;
    const failedDraft = chat.state.restoreDraft;
    setDraft((current) => current || failedDraft);
    chat.clearRestoreDraft();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chat.state.restoreDraft]);

  const handleSend = (
    value: string,
    skillId?: string | null,
    attachmentIds?: string[],
    onAccepted?: () => void,
    knowledgeBaseIds?: string[],
    imageAttachmentIds?: string[],
    onAttachmentsPrepared?: (attachments: AttachmentSummary[]) => void,
  ) => {
    stopReadAloud();
    void chat.sendMessage(
      value,
      skillId,
      onAccepted,
      attachmentIds,
      knowledgeBaseIds,
      () => setDraft((current) => current === value ? "" : current),
      imageAttachmentIds,
      onAttachmentsPrepared,
    );
  };

  const chatOptions = useRef<{ skillId: string | null; knowledgeBaseIds: string[] }>({
    skillId: null, knowledgeBaseIds: [],
  });
  const onChatOptions = useCallback((skillId: string | null, knowledgeBaseIds: string[]) => {
    chatOptions.current = { skillId, knowledgeBaseIds };
  }, []);
  const { submitUIAction } = chat;
  const submitAction = useCallback<SubmitUIAction>((action, label) => {
    const { skillId, knowledgeBaseIds } = chatOptions.current;
    return submitUIAction(action, skillId, knowledgeBaseIds, label);
  }, [submitUIAction]);
  const latestCompleted = [...chat.state.messages].reverse().find((message) =>
    message.role === "assistant" && message.status === "completed")?.id;

  const hasMessages = chat.state.messages.length > 0;
  const showWelcome = !hasMessages && !chat.state.historyLoading &&
    !chat.state.approval && !chat.state.userQuestion && !chat.state.error;
  const userName = session.account.user_name_zh || session.userId || "用户";
  const currentConversation = session.conversationId
    ? session.conversations.find((item) => item.id === session.conversationId)
      ?? session.recents.find((item) => item.id === session.conversationId)
      ?? session.optimisticConversations.find((item) => item.id === session.conversationId)
    : null;
  const chatMatchesSelection = Boolean(session.conversationId && chat.state.conversationId === session.conversationId);
  const conversationTitle = currentConversation?.title
    || (chatMatchesSelection ? chat.state.conversationTitle : null)
    || "准备开始";
  const conversationProjectId = currentConversation
    ? currentConversation.project_id
    : chatMatchesSelection && chat.state.conversationProjectId
      ? chat.state.conversationProjectId
      : session.conversationId ? session.projectId : null;
  const projectName = session.projects.find((project) => project.id === conversationProjectId)?.name;
  const topbarTitle = projectName ? `${projectName}/${conversationTitle}` : conversationTitle;
  const workspaceProjectId = currentConversation
    ? (currentConversation.project_id ?? "")
    : (chatMatchesSelection && chat.state.conversationProjectId
        ? chat.state.conversationProjectId
        : (session.projectId || ""));
  // 空白页首次因拖拽/粘贴/发送取得 draftConversationId 时仍属同一会话槽位，
  // 保持 ArtifactWorkspace 的 key 稳定，避免卸载 Composer 和 AttachmentDialog。
  const controls = useWorkspaceControls();
  const committed = useRef({
    userId: session.userId,
    projectId: workspaceProjectId,
    conversationId: session.conversationId,
    slot: 0,
  });
  const workspaceSlot = committed.current;
  let currentWorkspaceSlot = workspaceSlot.slot;
  if (
    workspaceSlot.userId !== session.userId ||
    workspaceSlot.projectId !== workspaceProjectId ||
    workspaceSlot.conversationId !== session.conversationId
  ) {
    const promotedDraft =
      workspaceSlot.userId === session.userId &&
      workspaceSlot.projectId === workspaceProjectId &&
      workspaceSlot.conversationId === null &&
      Boolean(session.conversationId) &&
      session.conversationId === session.draftConversationId;
    currentWorkspaceSlot = promotedDraft ? workspaceSlot.slot : workspaceSlot.slot + 1;
  }
  useLayoutEffect(() => {
    committed.current = {
      userId: session.userId,
      projectId: workspaceProjectId,
      conversationId: session.conversationId,
      slot: currentWorkspaceSlot,
    };
  });

  return (
    <KnowledgeCitationProvider>
    <ArtifactWorkspace key={currentWorkspaceSlot} userId={session.userId} conversationId={session.conversationId} projectId={conversationProjectId ?? null} projectName={projectName} messages={chatMatchesSelection ? chat.state.messages : []} onLocateMessage={chat.loadMessage}>
    <div className={showWelcome ? "chat-view is-empty" : "chat-view"}>
      <header className="topbar">
        <div className="topbar-leading">
          <button
            type="button"
            className="icon-button sidebar-reopen sidebar-panel-toggle"
            onClick={() =>
              controls.openSidebar()
            }
            aria-label="展开侧栏"
            title="展开侧栏"
          >
            <Icon name="panel-left" size={18} />
          </button>
          <div className="topbar-session-name">
            {topbarTitle}
          </div>
        </div>
        <div className="topbar-actions"><ArtifactTrigger /></div>
      </header>

      <div className="conversation" ref={scrollRef} aria-label="聊天记录"
        onScroll={() => {
          if (!active) return;
          readingPosition.current = scrollRef.current?.scrollTop ?? 0;
          setAwayFromBottom(!scroll.isNearBottom());
        }}>
        {chat.state.historyLoading && !hasMessages ? (
          <div className="conversation-state">
            <Spin />
            <p>正在加载会话…</p>
          </div>
        ) : showWelcome ? (
          <div className="welcome">
            <div className="welcome-mark">
              <img
                src="/assets/brand/melonclaw-word-transparent.webp"
                alt="MelonClaw"
              />
            </div>
          </div>
        ) : (
            <div className="message-list" aria-busy={chat.state.historyLoading}>
            {chat.state.messages.map((message) => (
              <MessageBubble
                key={`${message.id}-${message.role}`}
                message={message}
                latestCompleted={latestCompleted === message.id}
                interactionBusy={chat.isRunning || chat.state.historyLoading || Boolean(chat.state.approval
                  || (chat.state.userQuestion && !userQuestionExpired) || chat.queue?.items.length || chat.queue?.blocked)}
                retryDisabled={chat.isRunning || chat.state.historyLoading}
                onUIAction={submitAction}
                pendingUIRetry={chat.pendingUIRetry?.source_assistant_message_id === message.id ? chat.pendingUIRetry : undefined}
                userName={userName}
                waitingFor={chat.state.userQuestion?.assistant_message_id === message.id ? "question" : chat.state.approval?.assistant_message_id === message.id ? "approval" : undefined}
                onSync={chat.reloadHistory}
                syncDisabled={chat.isRunning || chat.state.historyLoading}
                conversationId={chat.state.conversationId}
                userId={session.userId}
                projectId={chat.state.conversationProjectId ?? session.projectId}
              />
            ))}
          </div>
        )}
      <div className="approval-inline" ref={approvalRef}>
        {chat.state.userQuestion ? (
          <UserQuestionPanel
            key={questionKey(chat.state.userQuestion)}
            question={chat.state.userQuestion}
            onSubmit={chat.submitUserInput}
            expired={userQuestionExpired}
          />
        ) : chat.state.approval ? (
          <ApprovalPanel
            key={approvalKey(chat.state.approval)}
            approval={chat.state.approval}
            onSubmit={chat.submitApproval}
          />
        ) : null}
      </div>
      {chat.state.error ? (
        <div className="chat-error" role="alert">
          <span>{chat.state.error}</span>
          {chat.state.messages.at(-1)?.errorCode === "model_execution_failed" && onOpenModelSettings ? <button type="button" onClick={onOpenModelSettings}>检查模型配置</button> : null}
          <button type="button" onClick={chat.reloadHistory} disabled={chat.isRunning || chat.state.historyLoading}>重新同步会话</button>
        </div>
      ) : null}
      </div>

      {chat.state.userQuestion || chat.state.approval ? (
        <div className="chat-attention" role="status">
          <Icon name={chat.state.userQuestion ? "message-circle" : "shield-check"} size={16} />
          {chat.state.userQuestion
            ? userQuestionExpired ? "问题已过期，可以发送新消息继续" : "发送已暂停，请先回答问题或让 AI 自己决定"
            : "发送已暂停，请先允许或拒绝待确认操作"}
          <button type="button" onClick={() => {
            approvalRef.current?.scrollIntoView({ block: "start" });
            approvalRef.current?.querySelector<HTMLElement>("section")?.focus({ preventScroll: true });
          }}>{chat.state.userQuestion ? "查看待处理问题" : "查看待确认操作"}</button>
        </div>
      ) : null}
      {hasMessages && awayFromBottom ? (
        <button type="button" className={`jump-to-latest${unread.hasUnread ? " has-unread" : ""}`} onClick={() => { unread.acknowledge(); scroll.scrollToBottom(true); }}>
          {unread.hasUnread ? "有新内容 · 回到最新消息" : "回到最新消息"}<Icon name="chevron-down" size={16} />
        </button>
      ) : null}

      <Composer
        onChatOptions={onChatOptions}
        active={active}
        queuePanel={chat.queue && (chat.queue.items.length > 0 || chat.queue.blocked) ? (
          <section className="chat-send-queue" aria-label="待发送消息">
            {chat.queue.blocked ? (
              <div className="chat-send-queue-row">
                <span role="status">{chat.queue.blocked.reason}{chat.queue.items.length ? "，待发送消息已保留" : ""}</span>
                {chat.queue.blocked.messageId || (chat.queue.blocked.attachmentPreparationFailed && chat.queue.items.length) ? (
                  <button type="button" disabled={chat.queue.checking || chat.isRunning} onClick={() => void chat.sendQueued()}>
                    {chat.queue.blocked.attachmentPreparationFailed
                      ? "重新识别并发送"
                      : chat.queue.items.length ? "核实并发送" : "核实上一轮"}
                  </button>
                ) : null}
              </div>
            ) : null}
            <ol>
              {chat.queue.items.map((item, index, items) => (
                <li
                  className={`chat-send-queue-row${queueDrag?.target === item.id ? " is-drop-target" : ""}`}
                  key={item.id}
                  onDragOver={(event) => {
                    if (!queueDrag || queueDrag.source === item.id || chat.queue?.sending === item.id) return;
                    event.preventDefault();
                    event.dataTransfer.dropEffect = "move";
                    if (queueDrag.target !== item.id) setQueueDrag({ source: queueDrag.source, target: item.id });
                  }}
                  onDrop={(event) => {
                    if (!queueDrag) return;
                    event.preventDefault();
                    chat.moveQueued(queueDrag.source, item.id);
                    setQueueDrag(null);
                  }}
                >
                  <button
                    type="button"
                    className="chat-send-queue-handle"
                    aria-label={`调整第 ${index + 1} 条待发送消息的顺序`}
                    title="拖动排序，或按上下方向键移动"
                    disabled={items.length < 2 || chat.queue?.sending === item.id}
                    draggable={items.length > 1 && chat.queue?.sending !== item.id}
                    onDragStart={(event) => {
                      event.dataTransfer.effectAllowed = "move";
                      event.dataTransfer.setData("text/plain", item.id);
                      setQueueDrag({ source: item.id });
                    }}
                    onDragEnd={() => setQueueDrag(null)}
                    onKeyDown={(event) => {
                      if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
                      event.preventDefault();
                      const target = items[index + (event.key === "ArrowUp" ? -1 : 1)];
                      if (target) chat.moveQueued(item.id, target.id);
                    }}
                  >
                    <span aria-hidden="true">⠿</span>
                  </button>
                  <Tooltip
                    title={item.preview}
                    placement="top"
                    styles={{ container: { fontSize: "var(--text-md)", whiteSpace: "pre-wrap", overflowWrap: "anywhere" } }}
                  >
                    <span>{item.preview || `${item.attachmentIds.length} 个附件`}</span>
                  </Tooltip>
                  {item.preview ? <button type="button" onClick={() => void copyText(item.preview).catch(() => undefined)}>复制</button> : null}
                  <button type="button" disabled={chat.queue?.sending === item.id} aria-label="移除待发送消息" title="移除" onClick={() => chat.removeQueued(item.id)}><Icon name="trash-2" size={14} /></button>
                </li>
              ))}
            </ol>
          </section>
        ) : null}
        queueEnabled={Boolean(session.conversationId)}
        hasQueuedMessages={Boolean(chat.queue?.items.length || chat.queue?.blocked)}
        onOpenProjectDialog={onOpenProjectDialog}
        onOpenModelSettings={onOpenModelSettings}
        initialSkill={initialSkill}
        onInitialSkillApplied={onInitialSkillApplied}
        value={draft}
        onChange={setDraft}
        onSend={handleSend}
        isRunning={chat.isRunning}
        preparingAttachments={chat.preparingAttachments}
        onStop={() => {
          stopReadAloud();
          chat.stopCurrent();
        }}
        pendingInteraction={chat.state.userQuestion && !userQuestionExpired ? "question" : chat.state.approval ? "approval" : null}
        disabled={session.conversationCreating || chat.state.historyLoading ||
          (Boolean(chat.state.error) && !chat.queue?.blocked)}
      />
    </div>
    </ArtifactWorkspace>
    </KnowledgeCitationProvider>
  );
}
