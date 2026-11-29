import { App } from "antd";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { AccountSettingsDialog } from "../src/components/AccountSettingsDialog";
import { UserPicker } from "../src/components/UserPicker";
import { apiRequest } from "../src/api/client";
import { getAuthConfig } from "../src/api/auth";

vi.mock("../src/api/client", () => ({ apiRequest: vi.fn() }));
vi.mock("../src/api/auth", () => ({ getAuthConfig: vi.fn() }));
vi.mock("../src/state/session", () => ({ useSession: () => ({ userId: "alice", users: [{ user_id: "alice", username: "Alice" }], changeUser: vi.fn() }) }));
beforeEach(() => {
  vi.resetAllMocks();
  Object.defineProperty(window, "matchMedia", { writable: true, value: vi.fn().mockImplementation(() => ({ matches: false, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() })) });
});
it.each([false, true])("shows switching only when the backend dev capability is %s", async (enabled) => {
  vi.mocked(getAuthConfig).mockResolvedValue({ passwordless: enabled, assistant_name: "Melon" });
  render(<App><UserPicker compact /></App>);
  await waitFor(() => expect(getAuthConfig).toHaveBeenCalled());
  if (enabled) expect(await screen.findByRole("button", { name: "更换用户" })).toBeTruthy();
  else expect(screen.queryByRole("button", { name: "更换用户" })).toBeNull();
});
it("rejects mismatched passwords before submitting and keeps the session after saving", async () => {
  const close = vi.fn();
  vi.mocked(apiRequest).mockResolvedValue({ ok: true });
  render(<App><AccountSettingsDialog open userId="alice" currentName="Alice" onSaved={() => {}} onClose={close} /></App>);
  fireEvent.click(screen.getByRole("tab", { name: "账号安全" }));
  const saveButton = screen.getByRole("button", { name: "保存密码" }) as HTMLButtonElement;
  expect(saveButton.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText("原密码"), { target: { value: "old-password" } });
  fireEvent.change(screen.getByLabelText("新密码"), { target: { value: "old-password" } });
  fireEvent.change(screen.getByLabelText("再次输入密码"), { target: { value: "old-password" } });
  await waitFor(() => expect(saveButton.disabled).toBe(false));
  fireEvent.click(saveButton);
  await screen.findByText("新密码不能与原密码相同");
  expect(apiRequest).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("新密码"), { target: { value: "new-password" } });
  fireEvent.change(screen.getByLabelText("再次输入密码"), { target: { value: "different" } });
  fireEvent.click(screen.getByRole("button", { name: "保存密码" }));
  await screen.findByText("两次输入的密码不一致");
  expect(apiRequest).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("再次输入密码"), { target: { value: "new-password" } });
  fireEvent.click(screen.getByRole("button", { name: "保存密码" }));
  await waitFor(() => expect(apiRequest).toHaveBeenCalledWith("/api/auth/password", { method: "POST", body: { current_password: "old-password", password: "new-password", confirm_password: "new-password" } }));
  expect(close).not.toHaveBeenCalled();
  expect((screen.getByLabelText("新密码") as HTMLInputElement).value).toBe("");
});
