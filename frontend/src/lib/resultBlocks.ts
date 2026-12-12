/** 与图表、附件及产物共享的数据类型。 */
export type AssetRef = { attachment_id: string } | { path: string };
export function assetKey(ref: AssetRef): string {
  return "path" in ref ? ref.path : `/attachments/${ref.attachment_id.toLowerCase()}`;
}
export function markdownAssetRef(href: string): AssetRef | null {
  try {
    const decoded = decodeURIComponent(href);
    return decoded.startsWith("/attachments/")
      ? parseAssetRef({ attachment_id: decoded.slice(13) }) : parseAssetRef({ path: decoded });
  } catch { return null; }
}
export type ResultSource = { id: string; title: string; url?: string; quote?: string; ref?: AssetRef; locator?: string };
export type Cell = string | number | boolean | null;
export type Chart = {
  title: string;
  chart: "line" | "bar";
  unit: string;
  x_label: string;
  series: string[];
  rows: (string | number | null)[][];
  sources: ResultSource[];
  note?: string;
};

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
function keys(value: Record<string, unknown>, allowed: string[]): boolean {
  return Object.keys(value).every((key) => allowed.includes(key));
}
export function safeExternalUrl(value: unknown): string | undefined {
  if (typeof value !== "string" || value.length > 2000 || /[\s\\]/.test(value)) return undefined;
  try {
    const parsed = new URL(value);
    return ["https:", "http:"].includes(parsed.protocol) && !parsed.username && !parsed.password ? parsed.href : undefined;
  } catch { return undefined; }
}
export function parseAssetRef(value: unknown): AssetRef | null {
  if (!record(value)) return null;
  if (keys(value, ["attachment_id"]) && typeof value.attachment_id === "string" && /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(value.attachment_id)) return { attachment_id: value.attachment_id };
  if (keys(value, ["path"]) && typeof value.path === "string" && value.path.length <= 1000 && value.path.startsWith("/outputs/") && !value.path.includes("\\") && ![...value.path].some((char) => char.charCodeAt(0) < 32) && value.path.slice(1).split("/").every((part) => part && !part.startsWith("."))) return { path: value.path };
  return null;
}
