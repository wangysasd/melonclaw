import { lazyView } from "./lazyView";
import type { StateStore } from "@json-render/core";
import { copyGenUI, getGenUICards, splitGenUI } from "../genui/anchors";
import type { GenUISpec, SubmitUIAction, UIAction } from "../genui/types";
import { useAssistantName } from "../state/assistantName";
import Bubble from "@ant-design/x/es/bubble";
import { Fragment, memo, useDeferredValue, useMemo, useRef, useState } from "react";

import { Icon } from "./Icon";
import { toolSummary } from "../lib/toolDisplay";
import { AuthorizedImage, AuthorizedLightbox, downloadAuthorized } from "./AuthorizedImage";
import { Markdown } from "./Markdown";
import { KnowledgeSourceAllow, useKnowledgeCitation } from "./KnowledgeCitationProvider";
import { knowledgeSourceLabel, messageKnowledgeSources } from "../lib/knowledgeSources";
import { MessageUsage } from "./MessageUsage";
import { ResultProvider } from "./ResultContext";
import { MessageArtifactCards } from "./ArtifactWorkspace";
import { FailureNotice } from "./FailureNotice";
import { ReadAloudControls } from "./ReadAloudControls";
import { StoppedRunNotice } from "./StoppedRunNotice";
import { AgentExecution, ExecutionElapsedTiming } from "./AgentExecution";
import type { ChatMessage } from "../state/chatStream";
import { buildAgentRun, isTerminalRun } from "../lib/agentRun";
import { attachmentBadge } from "../lib/attachmentFiles";
import { environmentChatDisplay } from "../lib/environmentChat";
import { copyText } from "../lib/clipboard";
import { canReadAloud } from "../lib/readAloud";
import { avatarStyle, formatMessageTime, userInitials } from "../lib/format";
import { attachmentContentUrl } from "../api/client";

const GenUIBlock = lazyView("可视化界面", () => import("../genui/GenUIBlock"));

function MessageAttachments({
  attachments,
  userId,
  projectId,
  conversationId,
}: {
  attachments: NonNullable<ChatMessage["attachments"]>;
  userId: string;
  projectId: string;
  conversationId: string | null;
}) {
  const [preview, setPreview] = useState<{ url: string; name: string } | null>(null);
  if (attachments.length === 0) return null;
  return (
    <>
      <div className="message-attachments" aria-label="消息附件">
        {attachments.map((attachment) => {
          const access = {
            userId,
            projectId: projectId || null,
            conversationId: projectId ? null : conversationId,
          };
          const url = attachmentContentUrl(attachment.attachment_id, access);
          const previewUrl = attachment.media_type === "image/tiff"
            ? attachmentContentUrl(attachment.attachment_id, access, true) : url;
          const isImage = attachment.kind === "image";
          return (
            <div className="message-attachment" key={attachment.attachment_id}>
              {isImage ? (
                <button
                  type="button"
                  className="message-attachment-thumb"
                  aria-label={`预览 ${attachment.file_name}`}
                  onClick={() => setPreview({ url: previewUrl, name: attachment.file_name })}
                >
                  <AuthorizedImage url={previewUrl} alt={attachment.file_name} />
                </button>
              ) : (
                <span className="attachment-file-icon" aria-hidden="true">
                  <Icon name="file-text" size={18} />
                  <span className="attachment-badge">{attachmentBadge(attachment.file_name)}</span>
                </span>
              )}
              <div className="message-attachment-info">
                <button type="button" className="message-attachment-download" onClick={() => void downloadAuthorized(url, attachment.file_name)}>{attachment.file_name}</button>
                <span>{isImage ? "图片" : attachment.parse_status === "failed" ? "解析失败" : "文档"}</span>
              </div>
            </div>
          );
        })}
      </div>
      {preview ? (
        <AuthorizedLightbox url={preview.url} alt={preview.name} onClose={() => setPreview(null)} />
      ) : null}
    </>
  );
}

function CopyButton({ getText }: { getText: () => string }) {
  const [feedback, setFeedback] = useState<"idle" | "ok" | "fail">("idle");

  const handleCopy = async () => {
    try {
      await copyText(getText());
      setFeedback("ok");
    } catch {
      setFeedback("fail");
    }
    window.setTimeout(() => setFeedback("idle"), 1800);
  };

  return (
    <button
      type="button"
      className="copy-button"
      onClick={() => void handleCopy()}
    >
      <Icon name="copy" size={14} />
      <span>{feedback === "ok" ? "已复制" : feedback === "fail" ? "复制失败" : "复制"}</span>
    </button>
  );
}

function MessageFooter({
  message,
  conversationId,
  userId,
}: {
  message: ChatMessage;
  conversationId: string | null;
  userId: string;
}) {
  const copyable = message.role !== "user" && Boolean(message.content) && message.status !== "streaming";
  const readable = canReadAloud(message) && Boolean(conversationId);
  if (!copyable && !readable) return null;
  return (
    <div className="message-actions">
      {copyable ? <CopyButton getText={() => copyGenUI(message.content, message.uiSpecs)} /> : null}
      {readable ? (
        <ReadAloudControls message={message} conversationId={conversationId ?? ""} userId={userId} />
      ) : null}
    </div>
  );
}

export const MessageBubble = memo(function MessageBubble({
  message,
  userName,
  waitingFor,
  onSync,
  syncDisabled,
  conversationId,
  userId,
  projectId,
  latestCompleted,
  interactionBusy,
  retryDisabled,
  onUIAction,
  pendingUIRetry,
}: {
  message: ChatMessage;
  userName: string;
  waitingFor?: "question" | "approval";
  onSync: () => void;
  syncDisabled: boolean;
  conversationId: string | null;
  userId: string;
  projectId: string;
  latestCompleted?: boolean;
  interactionBusy?: boolean;
  retryDisabled?: boolean;
  onUIAction?: SubmitUIAction;
  pendingUIRetry?: UIAction;
}) {
  const cardStoresRef = useRef<Map<string, StateStore>>(new Map());
  const assistantName = useAssistantName();
  const citation = useKnowledgeCitation();
  const sources = useMemo(
    () => message.role === "assistant" ? messageKnowledgeSources(message, window.location.origin) : null,
    [message],
  );
  const metaLabel = message.role === "user" ? userName : assistantName;
  const metaDetail =
    message.role === "user"
      ? formatMessageTime(message.timestamp ?? null)
      : "";
  const run = useMemo(
    () =>
      message.role === "assistant" ? buildAgentRun(message, conversationId) : null,
    [message, conversationId],
  );
  // 生成中的最后一个无工具 step 只作临时预览；终态仍使用服务端的最终正文。
  const displayContent = run ? run.finalAnswer ?? run.liveAnswer ?? "" : message.content;
  const userContent = message.role === "user" ? environmentChatDisplay(message.content) : null;
  const deferredContent = useDeferredValue(displayContent);
  const renderedContent = run?.status === "running" ? displayContent : deferredContent;
  const genUI = useMemo(
    () => getGenUICards(message.steps, message.uiSpecs),
    [message.steps, message.uiSpecs],
  );
  const streaming = run?.status === "running";
  const layout = splitGenUI(renderedContent, genUI.cards, { streaming });
  const remainingCards = [...layout.remaining.values()];
  const topRemaining = remainingCards.filter((card) => card.mode !== "interactive");
  const bottomRemaining = remainingCards.filter((card) => card.mode === "interactive");
  const renderCard = (card: GenUISpec) => (
    <GenUIBlock key={card.ui_id} card={card} messageId={message.id} readOnly={!latestCompleted || streaming}
        busy={Boolean(interactionBusy)} retryDisabled={Boolean(retryDisabled)}
        cardStoresRef={cardStoresRef} onSubmit={onUIAction}
        pendingRetry={pendingUIRetry?.ui_id === card.ui_id ? pendingUIRetry : undefined} />
  );
  const renderMarkdown = (text: string) => (
    <Markdown source={text} streaming={streaming} />
  );


  return (
    <ResultProvider userId={userId} conversationId={conversationId ?? ""} projectId={projectId || null} messageId={message.id}>
    <article className={`message ${message.role}`} id={`message-${message.id}`} tabIndex={-1}>
      <div
        className={`avatar ${message.role === "user" ? "user-avatar" : "assistant-avatar"}`}
        style={message.role === "user" ? avatarStyle(userId) : undefined}
        role={message.role === "user" ? "img" : undefined}
        aria-label={message.role === "user" ? userName : undefined}
      >
        {message.role === "user" ? userInitials(userName, userId) : (
          <img
            src="/assets/brand/melonclaw-mark-transparent.webp"
            alt={assistantName}
          />
        )}
      </div>
      <div className="message-content">
        <div className="message-meta">
          <span className="message-author">{metaLabel}</span>
          {metaDetail ? <span className="message-time">{metaDetail}</span> : null}
        </div>
        {run ? (
          <AgentExecution
            run={run}
            events={message.observations}
            messageStatus={message.status}
            waitingFor={waitingFor}
          />
        ) : null}
        {message.approvalReceipts?.map((receipt) => <div className="approval-receipt" role="status" key={receipt.batchId}>
          {receipt.actions.map((action, index) => <p key={index}>
            {toolSummary(action.name)} · {({ approve: "已允许本次", reject: "已拒绝", edit: "已提交修改参数", respond: "已提供结果" })[action.decision]}
          </p>)}
          <span>决定已接收，后续执行结果见执行过程。</span>
        </div>)}
        <MessageAttachments
          attachments={message.attachments ?? []}
          userId={userId}
          projectId={projectId}
          conversationId={conversationId}
        />
        <KnowledgeSourceAllow allow={message.role === "assistant" && sources?.enforce ? sources.keys : null}>
        <div className="message-body">
          {streaming && [...genUI.pending].map(([id, title]) => <p key={id} role="status">正在生成「{title}」…</p>)}
          {genUI.cards.size > 0 && message.status !== "completed" && !streaming &&
            <p className="result-muted" role="status">{message.errorCode === "network_disconnected"
              ? "正在同步界面卡片保存状态…" : "本轮未完全结束 · 只读展示"}</p>}
          {run?.status === "running" && run.liveAnswer ? <span className="assistant-live-label">生成中</span> : null}
          {topRemaining.map(renderCard)}
          {userContent !== null || displayContent ? (
            <Bubble
              placement={message.role === "user" ? "end" : "start"}
              variant={message.role === "assistant" ? "borderless" : "filled"}
              content={userContent ?? layout.segments.map((segment, index) => (
                "card" in segment
                  ? renderCard(segment.card)
                  : <Fragment key={index}>{renderMarkdown(segment.text)}</Fragment>
              ))}
              footerPlacement="outer-end"
              footer={userContent?.trim() ? <CopyButton getText={() => userContent} /> : undefined}
            />
          ) : null}
          {bottomRemaining.map(renderCard)}
        </div>
        {sources?.listed.length ? <ul className="knowledge-answer-sources" aria-label="知识库来源">
          {sources.listed.map((card) => <li key={card.source_url}>
            <button type="button" onClick={() => citation?.openFromHref(card.source_url)}>{knowledgeSourceLabel(card)}</button>
          </li>)}
        </ul> : null}
        </KnowledgeSourceAllow>
        {run ? <ExecutionElapsedTiming run={run} /> : null}
        {message.role === "assistant" && message.status === "completed" ? <MessageArtifactCards artifacts={message.artifacts} /> : null}
        {run && message.status !== "streaming" ? <FailureNotice message={message} run={run} onSync={onSync} syncDisabled={syncDisabled} /> : null}
        {message.status === "cancelled" && run ? <StoppedRunNotice run={run} events={message.observations} onSync={onSync} syncDisabled={syncDisabled} /> : null}
        {run && isTerminalRun(run.status) ? <MessageUsage events={message.observations} /> : null}
        <MessageFooter message={message} conversationId={conversationId} userId={userId} />
      </div>
    </article>
    </ResultProvider>
  );
});

/** 聊天主视图：消息与审批共用阅读流，底部保留输入区与状态提醒。 */
