import { afterEach, describe, expect, it, vi } from "vitest";
import {
  clearBindDraft, clearLoginDraft, readBindDraft, readLoginDraft,
  sanitizeAuthDrafts, writeBindDraft, writeLoginDraft,
} from "../src/lib/loginDraft";

const loginKey = "melonclaw.login-draft.v1";
const bindKey = "melonclaw.bind-draft.v1";
const phone = { phone_number: "sample", challengeId: "challenge", waitUntil: 1000 };
const login = { mode: "register" as const, login_identifier: "alice", ...phone };
const bind = { user_id: "alice", ...phone };

afterEach(() => {
  vi.restoreAllMocks();
  sessionStorage.clear();
  localStorage.clear();
});

describe.each([
  { kind: "login", key: loginKey, safe: login, read: readLoginDraft, write: writeLoginDraft, clear: clearLoginDraft,
    fields: ["login_secret", "confirm_secret", "verify_code", "password", "unexpected"] },
  { kind: "bind", key: bindKey, safe: bind, read: () => readBindDraft("alice"), write: writeBindDraft, clear: clearBindDraft,
    fields: ["password", "verify_code", "login_secret", "confirm_secret", "unexpected"] },
])("$kind draft", ({ key, safe, read, write, clear, fields }) => {
  it.each(fields)("purges previously stored %s before form mount", (field) => {
    sessionStorage.setItem(key, JSON.stringify({ ...safe, [field]: "private-input" }));
    sanitizeAuthDrafts();
    expect(read()).toEqual(safe);
    expect(JSON.parse(sessionStorage.getItem(key)!)).toEqual(safe);
  });

  it.each(fields)("does not save %s even if the caller supplies it", (field) => {
    const draft = { ...login, ...bind, [field]: "private-input" };
    write(draft);
    expect(JSON.parse(sessionStorage.getItem(key)!)).toEqual(safe);
    expect(localStorage.length).toBe(0);
    expect(location.href).not.toContain("private-input");
  });

  it.each(fields)("removes the entire draft including %s", (field) => {
    sessionStorage.setItem(key, JSON.stringify({ ...safe, [field]: "private-input" }));
    clear();
    expect(sessionStorage.getItem(key)).toBeNull();
    expect(read()).toBeNull();
  });
});

it.each(["{", "[]", "null", '{"mode":"unsupported"}'])("removes malformed login drafts %s", (raw) => {
  sessionStorage.setItem(loginKey, raw);
  sanitizeAuthDrafts();
  expect(sessionStorage.getItem(loginKey)).toBeNull();
});

it.each(["bob", undefined])("does not restore a binding for a different or absent owner %s", (owner) => {
  sessionStorage.setItem(bindKey, JSON.stringify({ ...bind, user_id: owner }));
  expect(readBindDraft("alice")).toBeNull();
  expect(sessionStorage.getItem(bindKey)).toBeNull();
});

it("keeps login usable if the browser rejects storage", () => {
  for (const method of ["getItem", "setItem", "removeItem"] as const) {
    vi.spyOn(Storage.prototype, method).mockImplementation(() => { throw new DOMException("blocked"); });
  }
  sanitizeAuthDrafts();
  writeLoginDraft(login);
  writeBindDraft(bind);
  expect(readLoginDraft()).toBeNull();
  expect(readBindDraft("alice")).toBeNull();
  clearLoginDraft();
  clearBindDraft();
});
