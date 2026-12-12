import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Markdown } from "../src/components/Markdown";
import GenUIBlock from "../src/genui/GenUIBlock";
import { ResultProvider } from "../src/components/ResultContext";
import { ResultAsset } from "../src/components/ResultAsset";
import { TextDiff } from "../src/components/TextDiff";
import { tableCsv } from "../src/lib/resultExport";
import { textDiff } from "../src/lib/textDiff";
import { ArtifactWorkspace } from "../src/components/ArtifactWorkspace";
import { ACCESS_TOKEN_STORAGE } from "../src/api/auth";

vi.mock("../src/components/ResultChartCanvas", () => ({ default: ({ chart }: { chart: { rows: unknown[][] } }) => <div data-testid="chart">{JSON.stringify(chart.rows)}</div> }));
const { metadata, blob, copy } = vi.hoisted(() => ({ metadata: vi.fn(), blob: vi.fn(), copy: vi.fn().mockResolvedValue(undefined) }));
vi.mock("../src/api/results", () => ({ resultFileMetadata: metadata, resultFileUrl: () => "/checked-result", fetchResultBlob: blob, conversationArtifacts: async () => ({ items: [] }) }));
vi.mock("../src/lib/clipboard", () => ({ copyText: copy }));
beforeEach(() => { copy.mockResolvedValue(undefined); });
afterEach(() => { cleanup(); vi.clearAllMocks(); vi.unstubAllGlobals(); });
const chart = { version: 1, type: "chart", title: "销售额", chart: "line", unit: "万元", x_label: "月份", series: ["销售"], rows: [["一月", 12], ["二月", null]], sources: [{ id: "1", title: "演示数据", url: "https://example.com/data" }], note: "模拟数据" };

describe("result components", () => {
  it("downloads exact plotted values, escaping CSV and spreadsheet formulas", () => {
    expect(tableCsv([["项目", "值"], ["=cmd()", -2], ['a,"b\nc', null], ["  +SUM(1)", true]])).toBe('"项目","值"\r\n"\'=cmd()","-2"\r\n"a,""b\nc",""\r\n"\'  +SUM(1)","true"');
  });
  it("renders completed explicit chart, collapsed matching table, units and sources", async () => {
    render(<GenUIBlock messageId="sales" readOnly busy={false} card={{
      version: 1, title: "销售额", ui_id: "ui_12345678", mode: "display",
      spec: { root: "chart", elements: { chart: { type: "Chart", props: chart } } },
    }} />);
    const renderedChart = await screen.findByTestId("chart");
    expect(renderedChart.closest("pre")).toBeNull();
    expect(screen.getByText("横轴：月份 · 单位：万元")).toBeTruthy();
    const summary = screen.getByText("查看绘图数据（2 行）");
    expect(summary.closest("details")?.open).toBe(false);
    fireEvent.click(summary);
    expect(screen.getByRole("cell", { name: "12" })).toBeTruthy();
    expect(screen.getByRole("cell", { name: "—" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "复制表格" }));
    await waitFor(() => expect(copy).toHaveBeenCalledWith("月份\t销售（万元）\n一月\t12\n二月\t"));
  });
  it("keeps retired result fences as readable code", async () => {
    const raw = `\`\`\`melon-result\n${JSON.stringify(chart)}`;
    const view = render(<Markdown source={raw} streaming />);
    expect(screen.queryByTestId("chart")).toBeNull();
    expect(view.container.textContent).toContain("销售额");
    view.rerender(<Markdown source={`${raw}\n\`\`\``} streaming />);
    expect(await screen.findByText("melon-result")).toBeTruthy();
    expect(screen.queryByTestId("chart")).toBeNull();
  });
  it("adds copy/download controls to existing Markdown table", async () => {
    render(<Markdown source={"| 名称 | 数量 |\n| --- | --- |\n| A | 2 |"} />);
    fireEvent.click(screen.getByRole("button", { name: "复制表格" }));
    await waitFor(() => expect(copy).toHaveBeenCalledWith("名称\t数量\nA\t2"));
    expect(screen.getByRole("button", { name: "下载 CSV" })).toBeTruthy();
  });
  it("never loads an external image and fetches owned images with the bearer token", async () => {
    metadata.mockResolvedValue({ file_name: "plot.png", size_bytes: 123, media_type: "image/png", preview_kind: "image" });
    localStorage.setItem(ACCESS_TOKEN_STORAGE, "image-token");
    const fetchMock = vi.fn().mockResolvedValue(new Response(new Blob(["png"])));
    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("URL", class extends URL {
      static createObjectURL = vi.fn(() => "blob:owned-image");
      static revokeObjectURL = vi.fn();
    });
    const { container } = render(<ResultProvider userId="owner" conversationId="conversation" projectId={null}><Markdown source="![外部](https://example.com/a.png)\n\n![图](/outputs/%E5%9B%BE.png)" /></ResultProvider>);
    expect(container.querySelector('img[src="https://example.com/a.png"]')).toBeNull();
    const image = await screen.findByAltText("图");
    expect(image.getAttribute("src")).toBe("blob:owned-image");
    expect(container.querySelector('img[src="/checked-result"]')).toBeNull();
    expect(fetchMock).toHaveBeenCalledWith("/checked-result", expect.objectContaining({
      cache: "no-store",
      headers: { Authorization: "Bearer image-token" },
    }));
    expect(metadata.mock.calls[0][0]).toEqual({ path: "/outputs/图.png" });
    fireEvent.error(image);
    expect(await screen.findByText(/图片加载失败/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "重新加载" })).toBeTruthy();
    localStorage.removeItem(ACCESS_TOKEN_STORAGE);
  });
  it("does not use an authenticated result url as img src when the token fetch fails", async () => {
    metadata.mockResolvedValue({ file_name: "plot.png", size_bytes: 123, media_type: "image/png", preview_kind: "image" });
    localStorage.setItem(ACCESS_TOKEN_STORAGE, "image-token");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: "请先登录。" }), { status: 401 })));
    const { container } = render(<ResultProvider userId="owner" conversationId="conversation" projectId={null}><Markdown source="![图](/outputs/%E5%9B%BE.png)" /></ResultProvider>);
    expect(await screen.findByText(/图片加载失败/)).toBeTruthy();
    expect(container.querySelector("img")).toBeNull();
    expect(localStorage.getItem(ACCESS_TOKEN_STORAGE)).toBeNull();
  });
});

describe("asset and diff boundaries", () => {
  it("shows authoritative metadata, readable text preview and download errors", async () => {
    const computedStyle = window.getComputedStyle.bind(window);
    vi.spyOn(window, "getComputedStyle").mockImplementation((element) => computedStyle(element));
    vi.stubGlobal("matchMedia", vi.fn().mockReturnValue({ matches: false, addListener: vi.fn(), removeListener: vi.fn() }));
    vi.stubGlobal("URL", class extends URL { static createObjectURL = vi.fn(() => "blob:test"); static revokeObjectURL = vi.fn(); });
    metadata.mockResolvedValue({ file_name: "实际名称.txt", size_bytes: 4, media_type: "text/plain", preview_kind: "text" });
    blob.mockResolvedValue({ size: 4, text: async () => "<script>plain text</script>" });
    render(<ArtifactWorkspace userId="owner" conversationId="conversation" projectId={null} messages={[]}><ResultProvider userId="owner" conversationId="conversation" projectId={null}><ResultAsset asset={{ path: "/outputs/result.txt" }} /></ResultProvider></ArtifactWorkspace>);
    expect(await screen.findByText("实际名称.txt")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "查看" }));
    expect(await screen.findByText("<script>plain text</script>")).toBeTruthy();
    expect(document.querySelector("script")).toBeNull();
    blob.mockRejectedValue(new Error("文件不可访问"));
    fireEvent.click(screen.getAllByRole("button", { name: "下载" })[0]);
    expect(await screen.findByText("文件不可访问")).toBeTruthy();
  });
  it("keeps unchanged lines and highlights added/removed lines, collapses long diffs", () => {
    expect(textDiff("same\nold\nend", "same\nnew\nend").lines).toEqual([{ kind: "same", text: "same" }, { kind: "removed", text: "old" }, { kind: "added", text: "new" }, { kind: "same", text: "end" }]);
    const { container } = render(<TextDiff before="same\nold" after="same\nnew" />);
    expect(container.querySelector(".diff-added")?.textContent).toContain("new");
    expect(container.querySelector(".diff-removed")?.textContent).toContain("old");
    const long = render(<TextDiff before={Array.from({ length: 30 }, (_, i) => `line${i}`).join("\n")} after="new" />);
    expect(long.container.querySelector("details")?.open).toBe(false);
  });
});
