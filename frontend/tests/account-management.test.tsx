import { App, ConfigProvider } from "antd";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { AccountManagement } from "../src/components/AccountManagement";
import { apiRequest } from "../src/api/client";

vi.mock("../src/api/client", () => ({ apiRequest: vi.fn() }));
vi.mock("../src/state/session", () => ({ useSession: () => ({ userId: "admin", refreshUsers: vi.fn().mockResolvedValue(undefined) }) }));
const user = { user_id: "alice", user_name_zh: "测试用户", tenant_id: "system", tenant_name_zh: "系统", tenant_enabled: true, created_at: "2026-10-06T00:00:00Z" };
function showAccounts() {
  render(<ConfigProvider theme={{ token: { motion: false } }}>
    <App><AccountManagement onClose={vi.fn()} /></App>
  </ConfigProvider>);
}

beforeEach(() => {
  vi.resetAllMocks();
  Object.defineProperty(window, "matchMedia", { writable: true, value: vi.fn().mockImplementation(() => ({ matches: false, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() })) });
  vi.mocked(apiRequest).mockImplementation(async (path) => path === "/api/admin/users" ? { items: [user] } : { items: [{ tenant_id: "system", tenant_name_zh: "系统", enabled: true }] });
});

it("edits a name without sending an immutable ID or password, then unmounts the form", async () => {
  showAccounts();
  await screen.findByText("测试用户");
  fireEvent.click(screen.getByRole("button", { name: /编\s*辑/ }));
  expect((screen.getByLabelText("用户 ID") as HTMLInputElement).disabled).toBe(true);
  expect(screen.queryByLabelText("初始密码")).toBeNull();
  fireEvent.change(screen.getByLabelText("用户名称"), { target: { value: "新名称" } });
  fireEvent.click(screen.getByRole("button", { name: /保\s*存/ }));
  await waitFor(() => expect(apiRequest).toHaveBeenCalledWith("/api/admin/users/alice", { method: "PATCH", body: { user_name_zh: "新名称", tenant_id: "system" } }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});

it("uses a separate password form and keeps errors reviewable", async () => {
  showAccounts();
  await screen.findByText("测试用户");
  fireEvent.click(screen.getByRole("button", { name: "修改密码" }));
  fireEvent.change(screen.getByLabelText("新密码"), { target: { value: "another-password" } });
  fireEvent.change(screen.getByLabelText("再次输入密码"), { target: { value: "another-password" } });
  vi.mocked(apiRequest).mockRejectedValueOnce(new Error("当前有请求正在执行，请稍后重试。"));
  fireEvent.click(screen.getByRole("button", { name: /保\s*存/ }));
  await screen.findByText("当前有请求正在执行，请稍后重试。");
  expect(screen.getByRole("dialog")).toBeTruthy();
  expect(apiRequest).toHaveBeenCalledWith("/api/admin/users/alice/password", { method: "POST", body: { password: "another-password", confirm_password: "another-password" } });
});


it("returns keyboard focus to the account action after cancelling its dialog", async () => {
  showAccounts();
  await screen.findByText("测试用户");
  const trigger = screen.getByRole("button", { name: "创建用户" });
  trigger.focus();
  fireEvent.click(trigger);
  await screen.findByRole("dialog");
  fireEvent.click(screen.getByRole("button", { name: /取\s*消/ }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  await waitFor(() => expect(document.activeElement).toBe(trigger));
});

it("uses the shared deletion layout and only deletes after explicit confirmation", async () => {
  showAccounts();
  await screen.findByText("测试用户");
  fireEvent.click(screen.getByRole("button", { name: /删\s*除/ }));
  let dialog = await screen.findByRole("dialog");
  expect(dialog.textContent).toContain("删除用户？");
  expect(within(dialog).getByText("用户 ID：alice")).toBeTruthy();
  expect(within(dialog).getByText("删除此用户后，个人数据将保留。")).toBeTruthy();
  const cancel = within(dialog).getByRole("button", { name: /取\s*消/ });
  await waitFor(() => expect(document.activeElement).toBe(cancel));
  fireEvent.click(cancel);
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(vi.mocked(apiRequest).mock.calls.some(([, options]) => options?.method === "DELETE")).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: /删\s*除/ }));
  dialog = await screen.findByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "确认删除" }));
  await waitFor(() => expect(apiRequest).toHaveBeenCalledWith("/api/admin/users/alice", { method: "DELETE" }));
});

it("displays unified phone verification details across registration, later binding, and deletion", async () => {
  const verificationId = "b4f63cfe30db4bb492ca04a4e875f396";
  const deletedBindId = "9d8c7b6a5f4e3d2c1b0a9f8e7d6c5b4a";
  const verified = {
    ...user,
    tenant_status: "active",
    phone_verified: true,
    phone_bound: true,
    bound_phone_tail: "8000",
    phone_bound_at: "2026-10-06T00:00:00Z",
    bound_verification_id: verificationId,
    phone_tail: "8000",
    verification_method: "短信验证码",
    verified_at: "2026-10-05T23:59:59Z",
    verification_id: verificationId,
  };
  const admin = { ...user, user_id: "admin", user_name_zh: "管理员", phone_verified: false };
  vi.mocked(apiRequest).mockImplementation(async (path) => {
    if (path === "/api/admin/users") return { items: [admin, verified] };
    if (path === "/api/admin/users?include_deleted=true") {
      return { items: [admin, { ...verified, tenant_status: "deleted", phone_bound: false, bound_phone_tail: null, bound_verification_id: null, deleted_phone_tail: "8000", deleted_phone_bound_at: "2026-10-06T00:00:00Z", deleted_phone_verification_id: verificationId },
        { ...user, user_id: "bob", user_name_zh: "无注册核验用户", tenant_status: "deleted", phone_verified: false, phone_bound: false,
          deleted_phone_tail: "1234", deleted_phone_bound_at: "2026-11-29T02:00:00Z", deleted_phone_verification_id: deletedBindId }] };
    }
    return { items: [] };
  });

  showAccounts();
  const active = within((await screen.findByText("测试用户")).closest("tr")!);
  const trigger = active.getByRole("button", { name: "alice 的手机号核验详情" });
  const adminRow = within(screen.getByText("管理员").closest("tr")!);
  expect(adminRow.queryByRole("button", { name: "admin 的手机号核验详情" })).toBeNull();
  fireEvent.click(trigger);
  const dialog = await screen.findByRole("dialog");
  expect(within(dialog).getByText("手机号核验详情")).toBeTruthy();
  for (const text of ["用户 ID", "alice", "创建时间", "手机号尾号", "8000", "核验场景", "注册时核验", "核验方式", "短信验证码", "核验时间", "验证编号", verificationId]) {
    expect(dialog.textContent).toContain(text);
  }
  expect(dialog.textContent).not.toContain("13800138000");
  expect(dialog.textContent).not.toContain("当前绑定");
  expect(dialog.textContent).not.toContain("注册核验");
  fireEvent.click(within(dialog).getByRole("button", { name: /关\s*闭/ }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

  const toolbar = within(screen.getByText("含已删除用户").closest<HTMLElement>(".account-toolbar")!);
  const search = toolbar.getByRole("textbox", { name: "搜索用户 ID、名称或验证编号" });
  fireEvent.change(search, {
    target: { value: verificationId },
  });
  expect(screen.queryByText("管理员")).toBeNull();
  fireEvent.click(toolbar.getByRole("checkbox", { name: "含已删除用户" }));
  const row = (await screen.findByText("已删除")).closest("tr")!;
  expect(within(row).queryByRole("button", { name: "修改密码" })).toBeNull();
  expect(within(row).getByRole("button", { name: "alice 的手机号核验详情" })).toBeTruthy();
  expect(row.textContent).toContain("***8000");
  fireEvent.change(search, { target: { value: deletedBindId } });
  const unverifiedRow = (await screen.findByText("无注册核验用户")).closest("tr")!;
  expect(within(unverifiedRow).getByText("已删除")).toBeTruthy();
  const oldPhone = within(unverifiedRow).getByRole("button", { name: "bob 的手机号核验详情" });
  expect(oldPhone.textContent).toBe("***1234");
  fireEvent.click(oldPhone);
  const oldDialog = await screen.findByRole("dialog");
  for (const text of ["用户 ID", "bob", "创建时间", "手机号尾号", "1234", "核验场景", "登录后补绑", "核验方式", "短信验证码", "核验时间", "验证编号", deletedBindId]) {
    expect(oldDialog.textContent).toContain(text);
  }
  expect(oldDialog.textContent).not.toContain("删除前绑定");
  expect(oldDialog.textContent).not.toContain("未绑定");
});

it("distinguishes a verified current binding from registration evidence", async () => {
  const bindVerificationId = "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d";
  const bound = {
    ...user,
    phone_verified: false,
    phone_bound: true,
    bound_phone_tail: "8000",
    phone_bound_at: "2026-11-29T02:00:00Z",
    bound_verification_id: bindVerificationId,
  };
  vi.mocked(apiRequest).mockImplementation(async (path) => path === "/api/admin/users" ? { items: [bound] } : { items: [] });
  showAccounts();
  const binding = await screen.findByRole("button", { name: "alice 的手机号核验详情" });
  expect(binding.textContent).toBe("***8000");
  fireEvent.click(binding);
  const dialog = await screen.findByRole("dialog");
  for (const value of ["手机号核验详情", "用户 ID", "创建时间", "手机号尾号", "8000", "核验场景", "登录后补绑", "核验方式", "短信验证码", "核验时间", "验证编号", bindVerificationId]) {
    expect(dialog.textContent).toContain(value);
  }
  expect(dialog.textContent).not.toContain("13800138000");
});
