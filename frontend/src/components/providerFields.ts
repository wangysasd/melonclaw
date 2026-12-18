export interface Notify {
  success: (content: string) => void;
  error: (content: string) => void;
}


export const PROVIDER_TYPE_OPTIONS = [
  { value: "openai_compatible", label: "OpenAI Completions API" },
  { value: "anthropic", label: "Anthropic Messages API" },
];

// Protocol endpoints confirmed for both types in the supplied provider table.
export const PROVIDER_PROTOCOL_URLS: Record<string, { openai_compatible: string; anthropic: string }> = {
  deepseek: { openai_compatible: "https://api.deepseek.com", anthropic: "https://api.deepseek.com/anthropic" },
  "alibaba-cn": { openai_compatible: "https://dashscope.aliyuncs.com/compatible-mode/v1", anthropic: "https://dashscope.aliyuncs.com/apps/anthropic" },
  alibaba: { openai_compatible: "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", anthropic: "https://dashscope-intl.aliyuncs.com/apps/anthropic" },
  "alibaba-coding-plan-cn": { openai_compatible: "https://coding.dashscope.aliyuncs.com/v1", anthropic: "https://coding.dashscope.aliyuncs.com/apps/anthropic" },
  "alibaba-coding-plan": { openai_compatible: "https://coding-intl.dashscope.aliyuncs.com/v1", anthropic: "https://coding-intl.dashscope.aliyuncs.com/apps/anthropic" },
  "kimi-for-coding": { openai_compatible: "https://api.kimi.com/coding/v1", anthropic: "https://api.kimi.com/coding" },
  zhipuai: { openai_compatible: "https://open.bigmodel.cn/api/paas/v4", anthropic: "https://open.bigmodel.cn/api/anthropic" },
  "zhipuai-coding-plan": { openai_compatible: "https://open.bigmodel.cn/api/coding/paas/v4", anthropic: "https://open.bigmodel.cn/api/anthropic" },
  zai: { openai_compatible: "https://api.z.ai/api/paas/v4", anthropic: "https://api.z.ai/api/anthropic" },
  "zai-coding-plan": { openai_compatible: "https://api.z.ai/api/coding/paas/v4", anthropic: "https://api.z.ai/api/anthropic" },
  xiaomi: { openai_compatible: "https://api.xiaomimimo.com/v1", anthropic: "https://api.xiaomimimo.com/anthropic" },
  "xiaomi-token-plan-cn": { openai_compatible: "https://token-plan-cn.xiaomimimo.com/v1", anthropic: "https://token-plan-cn.xiaomimimo.com/anthropic" },
  "moonshotai-cn": { openai_compatible: "https://api.moonshot.cn/v1", anthropic: "https://api.moonshot.cn/anthropic" },
  "minimax-cn": { openai_compatible: "https://api.minimaxi.com/v1", anthropic: "https://api.minimaxi.com/anthropic" },
  openrouter: { openai_compatible: "https://openrouter.ai/api/v1", anthropic: "https://openrouter.ai/api" },
};

// The table has no confirmed Anthropic endpoint for these system templates.
export const NO_ANTHROPIC_PRESET = new Set([
  "openai", "moonshotai", "minimax", "modelscope", "opencode", "opencode-go",
  "siliconflow-cn", "siliconflow",
]);

export function parseJsonObject(value: string, label: string): Record<string, unknown> {
  let parsed: unknown;
  try { parsed = JSON.parse(value); } catch { throw new Error(`${label}必须是有效的 JSON 对象`); }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error(`${label}必须是 JSON 对象`);
  return parsed as Record<string, unknown>;
}

export function parseProviderHeaders(value: string): Record<string, string> | undefined {
  if (!value.trim()) return undefined;
  const headers = parseJsonObject(value, "请求头");
  if (Object.values(headers).some((item) => typeof item !== "string")) {
    throw new Error("请求头的值必须是字符串");
  }
  return headers as Record<string, string>;
}

/**
 * 模型供应商区：先配供应商，再进供应商配模型。
 * - 顶栏：搜索 + 新增供应商（仅 admin）+ 刷新；
 * - 分组：已启用大卡 / 未启用小卡；
 * - 点击卡片：admin 进供应商编辑弹窗，普通用户进“我的 Key”弹窗；
 * - 卡片 footer「管理模型」进模型管理弹窗（含远端拉取一键启用）。
 */
