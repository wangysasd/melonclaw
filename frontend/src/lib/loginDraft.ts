export type LoginMode = "password" | "sms" | "register" | "reset";

interface ChallengeDraft {
  phone_number: string;
  challengeId: string;
  waitUntil: number;
}

export interface LoginDraft extends ChallengeDraft {
  mode: LoginMode;
  login_identifier: string;
}

export interface BindDraft extends ChallengeDraft {
  user_id: string;
}

const LOGIN_KEY = "melonclaw.login-draft.v1";
const BIND_KEY = "melonclaw.bind-draft.v1";

function remove(key: string) {
  try { sessionStorage.removeItem(key); } catch { /* 存储禁用时仍允许登录。 */ }
}

function read(key: string): Record<string, unknown> | null {
  try {
    const raw = sessionStorage.getItem(key);
    if (raw === null) return null;
    const data = JSON.parse(raw);
    if (data && typeof data === "object" && !Array.isArray(data)) return data;
  } catch { /* 损坏的旧草稿不能阻止挂载。 */ }
  remove(key);
  return null;
}

function save(key: string, draft: LoginDraft | BindDraft | null) {
  if (!draft) return remove(key);
  try { sessionStorage.setItem(key, JSON.stringify(draft)); } catch { remove(key); }
}

function text(value: unknown): string {
  return typeof value === "string" ? value : "";
}

// 读取旧数据和写入表单共用显式白名单，运行时也拒绝透传附加字段。
function challenge(data: Partial<Record<keyof ChallengeDraft, unknown>>): ChallengeDraft {
  return {
    phone_number: text(data.phone_number),
    challengeId: text(data.challengeId),
    waitUntil: typeof data.waitUntil === "number" && Number.isFinite(data.waitUntil) ? data.waitUntil : 0,
  };
}

function login(data: Record<string, unknown> | LoginDraft | null): LoginDraft | null {
  const mode = data?.mode;
  if (!data || (mode !== "password" && mode !== "sms" && mode !== "register" && mode !== "reset")) return null;
  return { mode, login_identifier: text(data.login_identifier), ...challenge(data) };
}

function binding(data: Record<string, unknown> | BindDraft | null): BindDraft | null {
  if (!data || !text(data.user_id)) return null;
  return { user_id: text(data.user_id), ...challenge(data) };
}

export function sanitizeAuthDrafts() {
  save(LOGIN_KEY, login(read(LOGIN_KEY)));
  save(BIND_KEY, binding(read(BIND_KEY)));
}

export function readLoginDraft() {
  return login(read(LOGIN_KEY));
}

export function writeLoginDraft(draft: LoginDraft) {
  save(LOGIN_KEY, login(draft));
}

export function clearLoginDraft() {
  remove(LOGIN_KEY);
}

export function readBindDraft(userId: string) {
  const draft = binding(read(BIND_KEY));
  if (draft && draft.user_id === userId) return draft;
  clearBindDraft();
  return null;
}

export function writeBindDraft(draft: BindDraft) {
  save(BIND_KEY, binding(draft));
}

export function clearBindDraft() {
  remove(BIND_KEY);
}

export function clearAuthDrafts() {
  clearLoginDraft();
  clearBindDraft();
}

export function remainingSeconds(waitUntil: number): number {
  return Math.max(0, Math.ceil((waitUntil - Date.now()) / 1000));
}
