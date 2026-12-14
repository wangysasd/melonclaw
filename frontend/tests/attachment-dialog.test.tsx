import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import type { ComponentProps } from "react";

import { AttachmentDialog } from "../src/components/AttachmentDialog";
import * as client from "../src/api/client";
import { validatePdfPages } from "../src/lib/attachmentPdf";
import type { AttachmentCapabilities, AttachmentSummary } from "../src/types/api";

vi.mock("../src/api/client", () => ({
  attachmentContentUrl: (id: string) => `/api/attachments/${id}/content`,
  deleteAttachment: vi.fn(),
  uploadAttachment: vi.fn(),
}));
vi.mock("../src/lib/attachmentPdf", () => ({ validatePdfPages: vi.fn() }));

type UploadedAttachment = AttachmentSummary & { derived_size_bytes?: number };

const capabilities: AttachmentCapabilities = {
  items: [
    { extension: ".png", media_type: "image/png", kind: "image", ocr: "text_model" },
    { extension: ".txt", media_type: "text/plain", kind: "text", ocr: null },
  ],
  max_file_bytes: 10,
  max_total_bytes: 25,
  max_per_message: 2,
  workspace_max_bytes: 100,
  image_max_pixels: 100,
  pdf_max_pages: 1, ocr_max_file_bytes: 10, ocr_max_pages: 1000,
};

function makeFile(name: string, size: number, type = "application/octet-stream"): File {
  return new File([new Uint8Array(size)], name, { type });
}

function uploaded(name: string, size: number): UploadedAttachment {
  return {
    attachment_id: `a-${name}`,
    file_name: name,
    media_type: "text/plain",
    kind: "text",
    size_bytes: size,
    parse_status: "pending",
    status: "staged",
  };
}

async function flush(): Promise<void> {
  await act(async () => {
    await Promise.resolve();
  });
}

function renderDialog(
  overrides: Partial<ComponentProps<typeof AttachmentDialog>> = {},
) {
  const onConfirm = vi.fn();
  const onClose = vi.fn();
  const dialog = (props: typeof overrides) => (
    <AttachmentDialog
      open
      sessionId={1}
      initialFiles={[]}
      capabilities={capabilities}
      userId="u1"
      projectId="p1"
      existingCount={0}
      existingTotalBytes={0}
      onClose={onClose}
      onConfirm={onConfirm}
      {...overrides}
      {...props}
    />
  );
  const view = render(dialog({}));
  return { view, rerender: (props: typeof overrides) => view.rerender(dialog(props)), onConfirm, onClose };
}

beforeEach(() => {
  vi.mocked(validatePdfPages).mockResolvedValue(null);
  vi.mocked(client.uploadAttachment).mockReset();
  vi.mocked(client.uploadAttachment).mockImplementation(async (_projectId, input) =>
    uploaded(input.file.name, input.file.size),
  );
  vi.mocked(client.deleteAttachment).mockReset();
  vi.mocked(client.deleteAttachment).mockResolvedValue({} as never);
});

describe("attachment dialog", () => {
  it("checks the effective PDF page limit before beginning the upload", async () => {
    vi.mocked(validatePdfPages).mockResolvedValueOnce("six.pdf 超过 PDF 页数上限 5 页。");
    renderDialog({
      modelId: "text", modelSupportsImage: false,
      capabilities: {
        ...capabilities, pdf_max_pages: 5,
        items: [{ extension: ".pdf", media_type: "application/pdf", kind: "pdf", ocr: "always" }],
      },
    });
    const file = makeFile("six.pdf", 5, "application/pdf");
    fireEvent.change(screen.getByLabelText("选择附件"), { target: { files: [file] } });
    expect(await screen.findByText(/超过 PDF 页数上限 5 页/)).toBeTruthy();
    expect(validatePdfPages).toHaveBeenCalledWith(file, 5, expect.any(AbortSignal));
    expect(client.uploadAttachment).not.toHaveBeenCalled();
  });
  it("states the upload requirements from capabilities", () => {
    renderDialog();
    expect(screen.getByText(/支持 PNG \/ TXT/)).toBeTruthy();
    expect(screen.getByText(/单个文件不超过 10 B/)).toBeTruthy();
    expect(screen.getByText(/单条消息最多 2 个、合计不超过 25 B/)).toBeTruthy();
  });

  it("uploads selected files and lists them", async () => {
    renderDialog();
    fireEvent.change(screen.getByLabelText("选择附件"), {
      target: { files: [makeFile("a.txt", 5, "text/plain"), makeFile("b.png", 4, "image/png")] },
    });
    expect(await screen.findByText("a.txt")).toBeTruthy();
    expect(screen.getByText("b.png")).toBeTruthy();
    await flush();
    expect(client.uploadAttachment).toHaveBeenCalledTimes(2);
    expect(screen.getAllByText("已上传")).toHaveLength(2);
  });

  it("keeps confirm disabled until something is uploaded", async () => {
    renderDialog();
    const ok = screen.getByRole("button", { name: "确认" }) as HTMLButtonElement;
    expect(ok.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("选择附件"), {
      target: { files: [makeFile("a.txt", 5, "text/plain")] },
    });
    await flush();
    expect((screen.getByRole("button", { name: "确认" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("rejects unsupported, oversized, and over-quota files", async () => {
    renderDialog();
    const input = screen.getByLabelText("选择附件");

    fireEvent.change(input, { target: { files: [makeFile("tool.exe", 1)] } });
    expect(screen.getByRole("alert").textContent).toContain("暂不支持");

    fireEvent.change(input, { target: { files: [makeFile("big.txt", 11, "text/plain")] } });
    expect(screen.getByRole("alert").textContent).toContain("单个附件上限");

    fireEvent.change(input, {
      target: {
        files: [
          makeFile("a.txt", 1, "text/plain"),
          makeFile("b.txt", 1, "text/plain"),
          makeFile("c.txt", 1, "text/plain"),
        ],
      },
    });
    expect(screen.getByRole("alert").textContent).toContain("最多添加 2 个附件");

    await flush();
    expect(client.uploadAttachment).toHaveBeenCalledTimes(2);
  });

  it("removes an item and deletes the staged attachment", async () => {
    renderDialog();
    fireEvent.change(screen.getByLabelText("选择附件"), {
      target: { files: [makeFile("a.txt", 5, "text/plain")] },
    });
    await flush();
    fireEvent.click(screen.getByRole("button", { name: "移除 a.txt" }));
    expect(screen.queryByText("a.txt")).toBeNull();
    expect(client.deleteAttachment).toHaveBeenCalledWith("a-a.txt", {
      userId: "u1",
      projectId: "p1",
    });
  });

  it("hands confirmed items to the caller without deleting them", async () => {
    const { onConfirm, onClose } = renderDialog();
    fireEvent.change(screen.getByLabelText("选择附件"), {
      target: { files: [makeFile("a.txt", 5, "text/plain")] },
    });
    await flush();
    fireEvent.click(screen.getByRole("button", { name: "确认" }));
    expect(onConfirm).toHaveBeenCalledTimes(1);
    expect(onConfirm.mock.calls[0][0][0].file_name).toBe("a.txt");
    expect(client.deleteAttachment).not.toHaveBeenCalled();
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("purges staged uploads when cancelled", async () => {
    const { onConfirm, onClose } = renderDialog();
    fireEvent.change(screen.getByLabelText("选择附件"), {
      target: { files: [makeFile("a.txt", 5, "text/plain")] },
    });
    await flush();
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    expect(client.deleteAttachment).toHaveBeenCalledWith("a-a.txt", {
      userId: "u1",
      projectId: "p1",
    });
    expect(onConfirm).not.toHaveBeenCalled();
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("uploads files passed in from the composer", async () => {
    renderDialog({ initialFiles: [makeFile("dropped.txt", 3, "text/plain")] });
    expect(await screen.findByText("dropped.txt")).toBeTruthy();
    await flush();
    expect(client.uploadAttachment).toHaveBeenCalledTimes(1);
  });

  it("waits for a conversation or project scope before auto-uploading initial files", async () => {
    const file = makeFile("pending.txt", 3, "text/plain");
    const { rerender } = renderDialog({ initialFiles: [file], projectId: null, conversationId: "" });
    await flush();
    expect(client.uploadAttachment).not.toHaveBeenCalled();

    rerender({ conversationId: "c-ready" });
    await flush();
    expect(client.uploadAttachment).toHaveBeenCalledTimes(1);
    expect(client.uploadAttachment).toHaveBeenCalledWith(
      { conversationId: "c-ready" },
      expect.objectContaining({ file }),
      expect.anything(),
    );
  });
});

it("labels the server page-limit failure per PDF and keeps a valid sibling", async () => {
  vi.mocked(client.uploadAttachment).mockImplementation(async (_, input) => {
    if (input.file.name === "six.pdf") throw Object.assign(new Error("页数超限"), { errorCode: "pdf_pages_exceeded" });
    return uploaded(input.file.name, input.file.size);
  });
  renderDialog({ capabilities: { ...capabilities, pdf_max_pages: 5,
    items: [...capabilities.items, { extension: ".pdf", media_type: "application/pdf", kind: "pdf", ocr: "always" }] } });
  fireEvent.change(screen.getByLabelText("选择附件"), { target: { files: [
    makeFile("six.pdf", 5, "application/pdf"), makeFile("ok.txt", 4, "text/plain"),
  ] } });
  expect(await screen.findByText("six.pdf 超过 PDF 页数上限 5 页。")).toBeTruthy();
  expect(screen.getByText("ok.txt")).toBeTruthy();
  expect(client.uploadAttachment).toHaveBeenCalledTimes(2);
  expect(client.deleteAttachment).not.toHaveBeenCalled();
});
