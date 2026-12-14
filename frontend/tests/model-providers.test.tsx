import { StrictMode } from "react";
import { App as AntdApp } from "antd";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ModelSection } from "../src/components/ModelProviders";
import { apiRequest, fetchRemoteModels, listManageableModels, listManageableProviders, testProviderConnection, updateProvider } from "../src/api/client";

vi.mock("../src/api/client", () => ({
  apiRequest: vi.fn(),
  fetchRemoteModels: vi.fn(),
  updateProvider: vi.fn(),
  testProviderConnection: vi.fn(),
  listManageableModels: vi.fn(),
  listManageableProviders: vi.fn(),
}));
afterEach(cleanup);
const notify = { success: vi.fn(), error: vi.fn() };

async function show(isAdmin: boolean, hasMyKey: boolean, providerType = "openai_compatible", modelsEndpoint: string | null = null, providerKey = "deepseek", sourceType = "system") {
  vi.mocked(listManageableProviders).mockResolvedValue({ items: [{
    provider_key: providerKey, display_name: "DeepSeek", scope: "global",
    source_type: sourceType, provider_type: providerType,
    api_key_env: "", has_request_headers: false, extra_config: {},
    base_url: "https://api.deepseek.com", models_endpoint: modelsEndpoint,
    enabled: true, has_api_key: true, has_my_key: hasMyKey,
    effective_has_key: true, enabled_models_count: 0, created_by: "admin",
  }] });
  vi.mocked(listManageableModels).mockResolvedValue({ items: [] });
  render(<AntdApp><ModelSection userId={isAdmin ? "admin" : "member"} isAdmin={isAdmin} canManageGlobalModels={isAdmin} notify={notify} /></AntdApp>);
  await screen.findByText("DeepSeek");
}

it("shows the admin's enabled provider and create action", async () => {
  await show(true, false);
  expect(screen.getByText("已启用（1）")).toBeTruthy();
  expect(screen.getByRole("button", { name: "新增供应商" })).toBeTruthy();
});

it("keeps shared providers outside a member's enabled group until a personal key exists", async () => {
  await show(false, false);
  expect(screen.getByText("未启用（1）")).toBeTruthy();
  expect(screen.queryByText("已启用（1）")).toBeNull();
  expect(screen.queryByRole("button", { name: "新增供应商" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "配置供应商：DeepSeek" }));
  expect(await screen.findByText("我的 Key · DeepSeek")).toBeTruthy();
});

it("allows members with personal keys to add models under the shared provider", async () => {
  await show(false, true);
  expect(screen.getByText("已启用（1）")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /管理模型/ }));
  expect(await screen.findByRole("radio", { name: "手动添加" })).toBeTruthy();
  expect(screen.getByLabelText("模型 ID")).toBeTruthy();
});


it("edits provider advanced settings and preserves the selected status when saving", async () => {
  await show(true, false);
  vi.mocked(updateProvider).mockResolvedValue({ ok: true });
  fireEvent.click(screen.getByRole("button", { name: "配置供应商：DeepSeek" }));
  expect(await screen.findByText("编辑供应商")).toBeTruthy();
  fireEvent.change(screen.getByLabelText("API Key Env"), { target: { value: "TEST_API_KEY" } });
  fireEvent.click(screen.getByText("高级配置"));
  fireEvent.change(screen.getByLabelText("请求头 JSON"), { target: { value: '{"X-Client":"test"}' } });
  fireEvent.change(screen.getByLabelText("扩展配置 JSON"), { target: { value: '{"enable_thinking":true}' } });
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "思考输出格式" }));
  fireEvent.click(await screen.findByText("独立思考字段（DeepSeek）"));
  fireEvent.click(screen.getByRole("switch", { name: "状态" }));
  fireEvent.click(screen.getByRole("button", { name: /确\s*定/ }));
  await waitFor(() => expect(updateProvider).toHaveBeenCalledWith("deepseek", expect.objectContaining({
    enabled: false, apiKeyEnv: "TEST_API_KEY", requestHeaders: { "X-Client": "test" },
    extraConfig: { _melonclaw: { reasoning_format: "reasoning_content" }, enable_thinking: true },
  })));
});

it("saves Anthropic without the OpenAI extension body", async () => {
  await show(true, false);
  vi.mocked(updateProvider).mockResolvedValue({ ok: true });
  fireEvent.click(screen.getByRole("button", { name: "配置供应商：DeepSeek" }));
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "Provider Type" }));
  fireEvent.click(await screen.findByText("Anthropic Messages API"));
  expect(screen.getByText(/客户端会追加 \/v1\/messages/)).toBeTruthy();
  expect((screen.getByLabelText("Base URL") as HTMLInputElement).value).toBe("https://api.deepseek.com/anthropic");
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "Provider Type" }));
  fireEvent.click(await screen.findByText("OpenAI Completions API"));
  expect((screen.getByLabelText("Base URL") as HTMLInputElement).value).toBe("https://api.deepseek.com");
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "Provider Type" }));
  fireEvent.click(await screen.findByText("Anthropic Messages API"));
  vi.mocked(testProviderConnection).mockResolvedValueOnce({ model_count: 1 });
  fireEvent.click(screen.getByRole("button", { name: /测试连接/ }));
  await waitFor(() => expect(testProviderConnection).toHaveBeenCalledWith(expect.objectContaining({
    providerKey: "deepseek",
    providerType: "anthropic",
    modelsEndpoint: "",
  })));
  await waitFor(() => expect(notify.success).toHaveBeenCalledWith("连接成功，可获取 1 个模型。"));
  fireEvent.click(screen.getByText("高级配置"));
  expect(screen.queryByRole("combobox", { name: "思考输出格式" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /确\s*定/ }));
  await waitFor(() => expect(updateProvider).toHaveBeenCalledWith("deepseek", expect.objectContaining({
    providerType: "anthropic",
    extraConfig: {},
  })));
});

it("shows the models endpoint help on focus", async () => {
  await show(true, false);
  fireEvent.click(screen.getByRole("button", { name: "配置供应商：DeepSeek" }));
  expect(screen.queryByText(/预计聊天请求地址/)).toBeNull();
  fireEvent.focus(screen.getByRole("button", { name: "Models Endpoint 说明" }));
  expect(await screen.findByText("仅用于获取模型列表；切换协议后请检查此地址。")).toBeTruthy();
});

it("disables Anthropic for a system provider without a confirmed endpoint", async () => {
  await show(true, false, "openai_compatible", null, "openai");
  fireEvent.click(screen.getByRole("button", { name: "配置供应商：DeepSeek" }));
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "Provider Type" }));
  const option = await screen.findByText("Anthropic Messages API");
  expect(option.closest(".ant-select-item-option")?.className).toContain("ant-select-item-option-disabled");
  fireEvent.click(option);
  expect((screen.getByLabelText("Base URL") as HTMLInputElement).value).toBe("https://api.deepseek.com");
});

it("keeps Anthropic available for manually added providers", async () => {
  await show(true, false, "openai_compatible", null, "manual-provider", "manual");
  fireEvent.click(screen.getByRole("button", { name: "配置供应商：DeepSeek" }));
  fireEvent.mouseDown(screen.getByRole("combobox", { name: "Provider Type" }));
  fireEvent.click(await screen.findByText("Anthropic Messages API"));
  expect(screen.getByText(/客户端会追加/)).toBeTruthy();
  expect((screen.getByLabelText("Base URL") as HTMLInputElement).value).toBe("https://api.deepseek.com");
});

it("enables the remote list for Anthropic with no explicit models endpoint", async () => {
  vi.mocked(fetchRemoteModels).mockResolvedValueOnce({ items: [] });
  await show(true, false, "anthropic");
  fireEvent.click(screen.getByRole("button", { name: /管理模型/ }));
  expect(await screen.findByRole("button", { name: "刷新远端模型" })).toBeTruthy();
  await waitFor(() => expect(fetchRemoteModels).toHaveBeenCalledWith("deepseek", expect.objectContaining({ userId: "admin", purpose: "chat" })));
});

it("rejects invalid JSON before saving", async () => {
  await show(true, false);
  vi.mocked(updateProvider).mockClear();
  fireEvent.click(screen.getByRole("button", { name: "配置供应商：DeepSeek" }));
  fireEvent.click(screen.getByText("高级配置"));
  fireEvent.change(screen.getByLabelText("扩展配置 JSON"), { target: { value: '[]' } });
  fireEvent.click(screen.getByRole("button", { name: /确\s*定/ }));
  expect(updateProvider).not.toHaveBeenCalled();
  expect(notify.error).toHaveBeenCalledWith("扩展配置必须是 JSON 对象");
});


it("keeps one confirm action and saves the selected provider status", async () => {
  await show(true, false);
  vi.mocked(updateProvider).mockClear().mockResolvedValue({ ok: true });
  fireEvent.click(screen.getByRole("button", { name: "配置供应商：DeepSeek" }));
  const status = screen.getByRole("switch", { name: "状态" });
  fireEvent.click(status);
  expect(screen.getAllByRole("button", { name: /确\s*定/ })).toHaveLength(1);
  fireEvent.click(status);
  expect(screen.getAllByRole("button", { name: /确\s*定/ })).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: /确\s*定/ }));
  await waitFor(() => expect(updateProvider).toHaveBeenCalledWith("deepseek", expect.objectContaining({ enabled: true })));
});


it("opens personal key dialogs with an empty input after closing an unsaved draft", async () => {
  await show(false, false);
  const open = () => fireEvent.click(screen.getByRole("button", { name: "配置供应商：DeepSeek" }));
  const input = () => screen.getByPlaceholderText("输入供应商API_Key(只保存不回显)") as HTMLInputElement;
  open();
  expect(input().value).toBe("");
  expect(input().autocomplete).toBe("new-password");
  fireEvent.change(input(), { target: { value: "test-unsaved-key" } });
  fireEvent.click(screen.getByRole("button", { name: "取 消" }));
  open();
  expect(input().value).toBe("");
});


it("discards an admin API key draft when the provider dialog closes", async () => {
  await show(true, false);
  const open = () => fireEvent.click(screen.getByRole("button", { name: "配置供应商：DeepSeek" }));
  open();
  const input = screen.getByLabelText("API Key") as HTMLInputElement;
  expect(input.value).toBe("");
  expect(input.autocomplete).toBe("new-password");
  fireEvent.change(input, { target: { value: "test-unsaved-admin-key" } });
  fireEvent.click(screen.getByRole("button", { name: /取\s*消/ }));
  open();
  expect((screen.getByLabelText("API Key") as HTMLInputElement).value).toBe("");
});


it("tests the entered unsaved model and clears the result when the ID changes", async () => {
  await show(true, false);
  vi.mocked(apiRequest).mockResolvedValueOnce({ ok: true });
  fireEvent.click(screen.getByRole("button", { name: /管理模型/ }));
  expect((await screen.findByRole("radio", { name: "从远端获取" }) as HTMLInputElement).disabled).toBe(true);
  expect((screen.getByRole("radio", { name: "手动添加" }) as HTMLInputElement).checked).toBe(true);
  const modelId = screen.getByLabelText("模型 ID");
  const button = screen.getByRole("button", { name: "测试链接" });
  expect(button.hasAttribute("disabled")).toBe(true);
  fireEvent.change(modelId, { target: { value: "test-model" } });
  fireEvent.click(button);
  await waitFor(() => expect(apiRequest).toHaveBeenCalledWith("/api/models/probe", expect.objectContaining({
    method: "POST", body: { provider_key: "deepseek", scope: "global", model_name: "test-model" },
  })));
  expect(await screen.findByText(/连接成功，模型已返回文本/)).toBeTruthy();
  fireEvent.change(modelId, { target: { value: "other-model" } });
  expect(screen.queryByText(/连接成功，模型已返回文本/)).toBeNull();
  expect(screen.getByText(/可能产生少量费用/)).toBeTruthy();
});


it("switches exclusively between remote fetch and manual add while preserving fetched candidates", async () => {
  vi.mocked(fetchRemoteModels).mockClear().mockResolvedValue({
    items: [
      { id: "deepseek-flash", display_name: "DeepSeek-V4.1-Flash" },
      { id: "deepseek-v4-pro", display_name: "DeepSeek-V4-Pro" },
    ],
  });
  await show(true, false, "openai_compatible", "/v1/models");
  fireEvent.click(screen.getByRole("button", { name: /管理模型/ }));

  expect((await screen.findByRole("radio", { name: "从远端获取" }) as HTMLInputElement).checked).toBe(true);
  expect(screen.queryByLabelText("模型 ID")).toBeNull();

  expect(await screen.findByText("DeepSeek-V4-Pro")).toBeTruthy();
  expect(fetchRemoteModels).toHaveBeenCalledTimes(1);

  fireEvent.click(screen.getByRole("radio", { name: "手动添加" }));
  expect(await screen.findByLabelText("模型 ID")).toBeTruthy();
  expect(screen.queryByText("DeepSeek-V4-Pro")).toBeNull();

  fireEvent.click(screen.getByRole("radio", { name: "从远端获取" }));
  expect(await screen.findByText("DeepSeek-V4-Pro")).toBeTruthy();
  expect(screen.queryByLabelText("模型 ID")).toBeNull();
  await waitFor(() => expect(fetchRemoteModels).toHaveBeenCalledTimes(2));

  fireEvent.click(screen.getByRole("button", { name: "刷新远端模型" }));
  await waitFor(() => expect(fetchRemoteModels).toHaveBeenCalledTimes(3));
});


it("shows remote errors and retries with the refresh button", async () => {
  vi.mocked(fetchRemoteModels).mockReset().mockRejectedValueOnce(new Error("远端暂时不可用")).mockResolvedValueOnce({ items: [{ id: "recovered", display_name: "恢复的模型" }] });
  await show(true, false, "openai_compatible", "/v1/models");
  fireEvent.click(screen.getByRole("button", { name: /管理模型/ }));
  expect((await screen.findByRole("alert")).textContent).toContain("远端暂时不可用");
  fireEvent.click(screen.getByRole("button", { name: "刷新远端模型" }));
  expect(await screen.findByText("恢复的模型")).toBeTruthy();
});

it("loads each catalog once in StrictMode and starts fresh reads on refresh", async () => {
  vi.mocked(listManageableProviders).mockClear().mockResolvedValue({ items: [] });
  vi.mocked(listManageableModels).mockClear().mockResolvedValue({ items: [] });
  render(<StrictMode><AntdApp><ModelSection userId="member" isAdmin={false} canManageGlobalModels={false} notify={notify} /></AntdApp></StrictMode>);
  await screen.findByText(/还没有模型供应商/);
  expect(listManageableProviders).toHaveBeenCalledTimes(1);
  expect(listManageableModels).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "刷新供应商列表" }));
  await waitFor(() => expect(listManageableModels).toHaveBeenCalledTimes(2));
  expect(listManageableProviders).toHaveBeenCalledTimes(2);
});

it("aborts both old catalog reads and ignores late failures on identity change", async () => {
  let rejectOld!: (reason: Error) => void;
  vi.mocked(listManageableProviders).mockClear().mockImplementationOnce(
    () => new Promise((_, reject) => { rejectOld = reject; }),
  ).mockResolvedValue({ items: [] });
  vi.mocked(listManageableModels).mockClear().mockImplementationOnce(
    () => new Promise(() => {}),
  ).mockResolvedValue({ items: [] });
  notify.error.mockClear();
  const view = (userId: string) => (
    <AntdApp><ModelSection userId={userId} isAdmin={false} canManageGlobalModels={false} notify={notify} /></AntdApp>
  );
  const { rerender } = render(view("first"));
  await waitFor(() => expect(listManageableModels).toHaveBeenCalledOnce());
  rerender(view("second"));
  await waitFor(() => expect(listManageableModels).toHaveBeenCalledTimes(2));
  expect(vi.mocked(listManageableProviders).mock.calls[0][1]?.aborted).toBe(true);
  expect(vi.mocked(listManageableModels).mock.calls[0][1]?.aborted).toBe(true);
  rejectOld(new Error("stale"));
  await screen.findByText(/还没有模型供应商/);
  expect(notify.error).not.toHaveBeenCalled();
});
