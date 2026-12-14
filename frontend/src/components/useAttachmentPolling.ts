import { type Dispatch, type SetStateAction } from "react";
import { useEffect, useMemo, useRef } from "react";
import { App as AntdApp } from "antd";

import { getAttachment } from "../api/client";
import type { AttachmentSummary } from "../types/api";

/** 解析轮询上限，略大于后端 attachment_parse_timeout_seconds（默认 300s）。 */
const PARSE_POLL_TIMEOUT_MS = 330_000;
const PARSE_POLL_INITIAL_MS = 1000;
const PARSE_POLL_MAX_MS = 5000;

export type ComposerAttachment = AttachmentSummary & {
  source: "upload";
  file?: File;
  clientRequestId?: string;
  /** 轮询超过上限仍未完成解析。 */
  parseTimedOut?: boolean;
  statusCheckFailed?: boolean;
};

export function isPolling(attachment: ComposerAttachment): boolean {
  return (
    attachment.source === "upload" &&
    !attachment.parseTimedOut &&
    (attachment.parse_status === "pending" || attachment.parse_status === "processing")
  );
}


export function useAttachmentPolling(
  attachments: ComposerAttachment[],
  setAttachments: Dispatch<SetStateAction<ComposerAttachment[]>>,
  attachmentAccess: Parameters<typeof getAttachment>[1],
) {
  const { message } = AntdApp.useApp();
  const notifiedParseFailureRef = useRef(new Set<string>());
  // 解析轮询：按附件 ID 集合调度，指数退避并在超过上限后标记超时。
  // 依赖只有稳定的 pendingKey，不会因为每次轮询回写状态而重建定时器。
  const pendingKey = useMemo(
    () =>
      attachments
        .filter(isPolling)
        .map((attachment) => attachment.attachment_id)
        .join(","),
    [attachments],
  );

  useEffect(() => {
    if (!pendingKey) return undefined;
    const ids = pendingKey.split(",");
    const controller = new AbortController();
    let timer: number | undefined;
    let delay = PARSE_POLL_INITIAL_MS;
    const startedAt = Date.now();

    const tick = async () => {
      const results = await Promise.all(
        ids.map((id) =>
          getAttachment(id, attachmentAccess, controller.signal)
            .catch(() => null),
        ),
      );
      if (controller.signal.aborted) return;
      const stillPending = results.some((result) => !result || result.parse_status === "pending" || result.parse_status === "processing");
      setAttachments((current) =>
        current.map((item) => {
          const next = results.find((result) => result?.attachment_id === item.attachment_id);
          if (!next) {
            if (ids.includes(item.attachment_id) && isPolling(item)) {
              return { ...item, statusCheckFailed: true };
            }
            return item;
          }
          if (next.parse_status === "failed" && !notifiedParseFailureRef.current.has(item.attachment_id)) {
            notifiedParseFailureRef.current.add(item.attachment_id);
            message.error(`${next.file_name} 解析失败，可以重试。`);
          }
          return { ...item, ...next, parseTimedOut: false, statusCheckFailed: false };
        }),
      );
      if (!stillPending) return;
      if (Date.now() - startedAt >= PARSE_POLL_TIMEOUT_MS) {
        setAttachments((current) =>
          current.map((item) =>
            ids.includes(item.attachment_id) ? { ...item, parseTimedOut: true } : item,
          ),
        );
        return;
      }
      delay = Math.min(Math.round(delay * 1.5), PARSE_POLL_MAX_MS);
      timer = window.setTimeout(() => void tick(), delay);
    };

    timer = window.setTimeout(() => void tick(), delay);
    return () => {
      controller.abort();
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [attachmentAccess, pendingKey, message, setAttachments]);
  return notifiedParseFailureRef;
}
