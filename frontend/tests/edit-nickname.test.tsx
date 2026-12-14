import { App } from "antd";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { AccountSettingsDialog } from "../src/components/AccountSettingsDialog";
import { GlobalNav } from "../src/components/GlobalNav";
import { UserPicker } from "../src/components/UserPicker";
import { logout, updateProfile } from "../src/api/auth";

const { refreshUsers, mockSession } = vi.hoisted(() => ({
  refreshUsers: vi.fn(),
  mockSession: {
    userId: "alice",
    smsLogin: false,
    account: {
      user_name_zh: "王小明", tenant_name_zh: "用户alice", tenant_status: "active", phone_tail: "1234",
      permissions: { bind_phone: false, switch_user: false },
    },
    users: [
      {
        user_id: "alice",
        user_name_zh: "王小明",
        username: "王小明",
        display_name: "王小明-用户alice",
        is_default: false,
        tenant_id: "u1",
        tenant_role: "member",
        tenant_status: "active",
      },
    ],
    status: { status: "ready" as const },
    modelOptions: [],
    changeUser: vi.fn(),
    refreshUsers: vi.fn(),
  },
}));

vi.mock("../src/api/auth", () => ({
  logout: vi.fn(),
  updateProfile: vi.fn(),
}));
vi.mock("../src/state/session", () => ({
  useSession: () => ({ ...mockSession, refreshUsers }),
}));

function showNavigation() {
  render(
    <App>
      <GlobalNav
        view="chat"
        onHome={vi.fn()}
        onResources={vi.fn()}
      />
    </App>,
  );
}

beforeEach(() => {
  vi.resetAllMocks();
  refreshUsers.mockResolvedValue(undefined);
  mockSession.smsLogin = false;
  mockSession.account.phone_tail = "1234";
  mockSession.account.permissions = { bind_phone: false, switch_user: false };
  vi.mocked(logout).mockResolvedValue(undefined);
  Object.defineProperty(window, "matchMedia", {
    configurable: true,
    writable: true,
    value: vi.fn().mockImplementation(() => ({
      matches: false,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
  });
});

it("validates blank input and trims the nickname before submitting", async () => {
  const close = vi.fn();
  const saved = vi.fn().mockResolvedValue(undefined);
  vi.mocked(updateProfile).mockResolvedValue({ ok: true, user_name_zh: "新昵称" });

  render(
    <App>
      <AccountSettingsDialog open userId="alice" currentName="小明" onClose={close} onSaved={saved} />
    </App>,
  );

  const input = screen.getByLabelText("用户昵称") as HTMLInputElement;
  expect(input.value).toBe("小明");
  const saveButton = screen.getByRole("button", { name: "保存昵称" }) as HTMLButtonElement;
  expect(saveButton.disabled).toBe(true);

  fireEvent.change(input, { target: { value: "   " } });
  expect(saveButton.disabled).toBe(true);
  fireEvent.change(input, { target: { value: " 小明 " } });
  expect(saveButton.disabled).toBe(true);
  fireEvent.change(input, { target: { value: "新".repeat(21) } });
  expect(saveButton.disabled).toBe(true);
  fireEvent.change(input, { target: { value: "新".repeat(20) } });
  expect(saveButton.disabled).toBe(false);
  expect(updateProfile).not.toHaveBeenCalled();

  fireEvent.change(input, { target: { value: "  新昵称  " } });
  fireEvent.click(saveButton);

  await waitFor(() => expect(updateProfile).toHaveBeenCalledWith({ user_name_zh: "新昵称" }));
  expect(saved).toHaveBeenCalledWith("新昵称");
  expect(close).not.toHaveBeenCalled();
  expect(input.value).toBe("新昵称");
  expect(saveButton.disabled).toBe(true);
});

it("opens one account dialog from the avatar and restores focus on close", async () => {
  vi.mocked(updateProfile).mockResolvedValue({ ok: true, user_name_zh: "李大明" });

  showNavigation();

  const avatarButton = await screen.findByRole("button", { name: "当前用户：王小明" });
  expect(screen.queryByRole("button", { name: "当前用户：王小明-用户alice" })).toBeNull();

  fireEvent.click(avatarButton);
  expect(await screen.findByText("王小明")).toBeTruthy();
  expect(screen.queryByText("王小明-用户alice")).toBeNull();

  const settings = screen.getByRole("menuitem", { name: "账号设置" });
  expect(screen.queryByRole("menuitem", { name: "修改昵称" })).toBeNull();
  expect(screen.queryByRole("menuitem", { name: "修改密码" })).toBeNull();
  fireEvent.click(settings);
  expect(await screen.findByRole("dialog", { name: "账号设置" })).toBeTruthy();
  expect(screen.getByText("用户 ID")).toBeTruthy();
  expect(screen.getByText("用户alice")).toBeTruthy();
  expect(screen.queryByText("u1")).toBeNull();
  expect(screen.queryByText("成员")).toBeNull();
  expect(screen.queryByText("租户 ID")).toBeNull();
  expect(screen.getByText("正常")).toBeTruthy();
  const input = await screen.findByLabelText("用户昵称");
  expect((input as HTMLInputElement).value).toBe("王小明");

  fireEvent.change(input, { target: { value: "李大明" } });
  fireEvent.click(screen.getByRole("button", { name: "保存昵称" }));

  await waitFor(() => expect(updateProfile).toHaveBeenCalledWith({ user_name_zh: "李大明" }));
  await waitFor(() => expect(refreshUsers).toHaveBeenCalledOnce());

  fireEvent.click(screen.getByRole("tab", { name: "协议与政策" }));
  expect(screen.getByRole("link", { name: "查看用户协议" }).getAttribute("href")).toBe("/terms");
  expect(screen.getByRole("link", { name: "查看隐私政策" }).getAttribute("href")).toBe("/privacy");
  expect(screen.getByRole("link", { name: "查看用户协议" }).getAttribute("target")).toBe("_blank");

  fireEvent.click(screen.getByRole("tab", { name: "账号安全" }));
  expect(await screen.findByText("已绑定（尾号 1234）")).toBeTruthy();
  expect(screen.getByLabelText("新密码")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  await waitFor(() => expect(document.activeElement).toBe(avatarButton));
}, 15_000);

it("offers direct phone binding inside security tab when sms login is enabled for unbound users", async () => {
  mockSession.smsLogin = true;
  mockSession.account.phone_tail = "";
  mockSession.account.permissions.bind_phone = true;
  showNavigation();

  const avatarButton = await screen.findByRole("button", { name: "当前用户：王小明" });
  fireEvent.click(avatarButton);
  fireEvent.click(await screen.findByRole("menuitem", { name: "账号设置" }));
  expect(await screen.findByRole("dialog", { name: "账号设置" })).toBeTruthy();

  fireEvent.click(screen.getByRole("tab", { name: "账号安全" }));
  expect(await screen.findByText("未绑定")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "绑定手机号" }));
  expect(await screen.findByRole("dialog", { name: "绑定手机号" })).toBeTruthy();
});

it("shows only user name without tenant suffix in UserPicker", async () => {
  mockSession.account.permissions.switch_user = true;

  render(
    <App>
      <UserPicker />
    </App>,
  );

  const trigger = await screen.findByRole("button", { name: "更换用户" });
  fireEvent.click(trigger);
  const item = await screen.findByRole("menuitem", { name: "王小明" });
  expect(item.textContent).not.toContain("王小明-用户alice");
});
