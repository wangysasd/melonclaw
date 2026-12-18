import { invalidateIdentity } from "./authLifecycle";
import { clearAuthDrafts } from "../lib/loginDraft";

export const ACCESS_TOKEN_STORAGE = "melonclaw.access-token";
let currentUser = "";
export function setRequestUser(userId: string) { if (currentUser !== userId) invalidateIdentity(); currentUser = userId; }
export function identityHeaders(): Record<string, string> {
  return currentUser ? { "X-Melonclaw-User": currentUser } : {};
}
export function accessToken(): string {
  try {
    return localStorage.getItem(ACCESS_TOKEN_STORAGE) ?? "";
  } catch {
    return "";
  }
}
export function storeAccessToken(token: string) {
  localStorage.setItem(ACCESS_TOKEN_STORAGE, token);
  clearAuthDrafts();
}
export function clearAccessToken() {
  if (accessToken()) clearAuthDrafts();
  localStorage.removeItem(ACCESS_TOKEN_STORAGE);
}
export function authHeader(): Record<string, string> {
  const token = accessToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}
export function requestHeaders(extra: Record<string, string> = {}): Record<string, string> {
  return { ...authHeader(), ...identityHeaders(), ...extra };
}
