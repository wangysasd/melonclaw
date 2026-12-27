import { authEvents, sharedIdentityRead } from "./authLifecycle";
import { clearAuthDrafts } from "../lib/loginDraft";
import { createRequestId } from "../lib/requestId";
import { conversationStorageKey, projectStorageKey, writeStorage } from "../state/storage";
import { apiRequest } from "./http";
import { clearAccessToken, storeAccessToken } from "./authHeaders";

export interface SessionPermissions {
  manage_system: boolean;
  manage_shared_skills: boolean;
  manage_shared_mcp: boolean;
  manage_global_models: boolean;
  manage_providers: boolean;
  manage_global_environment: boolean;
  moderate_knowledge: boolean;
  manage_other_tasks: boolean;
  switch_user: boolean;
  bind_phone: boolean;
}

export interface AuthUser {
  permissions: SessionPermissions;
  tenant_status: string;
  tenant_role: string;
  user_id: string;
  user_name_zh: string;
  tenant_id: string;
  tenant_name_zh: string;
  phone_tail: string;
}
export interface AuthConfig {
  passwordless: boolean;
  assistant_name: string;
  registration: boolean;
  invite_code_required: boolean;
  sms_login: boolean;
  operator_name?: string;
  operator_email?: string;
}
export interface SmsChallengeResult {
  challenge_id: string;
  expires_in: number;
  resend_after: number;
}
export const AUTH_EVENT = "melonclaw-auth-change";
export const AUTH_STORAGE = "melonclaw.auth-change";
export * from "./authHeaders";
export function notifyAuthChange() {
  authEvents.dispatchEvent(new Event(AUTH_EVENT));
  writeStorage(AUTH_STORAGE, createRequestId());
}
export const getAuthSession = sharedIdentityRead(() => apiRequest<AuthUser>("/api/auth/session"));
export const getAuthConfig = sharedIdentityRead(() => apiRequest<AuthConfig>("/api/auth/config"));
export const sendSmsChallenge = (phone: string, purpose: "register" | "login" | "reset") =>
  apiRequest<SmsChallengeResult>("/api/auth/sms/challenges", { method: "POST", body: { phone, purpose } });
export const resetPasswordWithSms = (body: {
  phone: string; challenge_id: string; code: string; password: string; confirm_password: string;
}) => apiRequest<{ ok: boolean; user_id: string }>("/api/auth/password/reset", { method: "POST", body });
export const sendBindChallenge = (phone: string) =>
  apiRequest<SmsChallengeResult>("/api/auth/phone/challenges", { method: "POST", body: { phone } });
export async function login(user_id: string, password: string) {
  const body = await apiRequest<{ access_token: string }>("/api/auth/login", { method: "POST", body: { user_id, password } });
  storeAccessToken(body.access_token);
  notifyAuthChange();
}
export async function passwordlessLogin() {
  const body = await apiRequest<{ access_token: string }>("/api/auth/passwordless", { method: "POST" });
  storeAccessToken(body.access_token);
  notifyAuthChange();
}
export async function loginWithSms(phone: string, challenge_id: string, code: string) {
  const body = await apiRequest<{ access_token: string }>("/api/auth/login/sms", { method: "POST", body: { phone, challenge_id, code } });
  storeAccessToken(body.access_token);
  notifyAuthChange();
}
export async function registerAccount(body: {
  invite_code?: string;
  user_id: string; password: string; confirm_password: string; phone: string; challenge_id: string; code: string;
}) {
  const result = await apiRequest<{ access_token: string }>("/api/auth/register", { method: "POST", body });
  storeAccessToken(result.access_token);
  notifyAuthChange();
}
export const bindPhone = (body: { password: string; phone: string; challenge_id: string; code: string }) =>
  apiRequest<{ ok: boolean; phone_tail: string }>("/api/auth/phone/bind", { method: "POST", body });
export const updateProfile = (body: { user_name_zh: string }) =>
  apiRequest<{ ok: boolean; user_name_zh: string }>("/api/auth/profile", { method: "PATCH", body });
export async function switchUser(user_id: string) {
  const body = await apiRequest<{ access_token: string }>("/api/auth/switch", { method: "POST", body: { user_id } });
  storeAccessToken(body.access_token);
  writeStorage(projectStorageKey(user_id), "");
  writeStorage(conversationStorageKey(user_id), "");
  notifyAuthChange();
}
export async function logout() {
  clearAuthDrafts();
  clearAccessToken();
  notifyAuthChange();
}
