import { expect, it, vi } from "vitest";
import { sharedRead } from "../src/api/sharedRead";
import { invalidateIdentity } from "../src/api/authLifecycle";
import { downloadSkill } from "../src/api/client";
import { knowledgeApi, type KnowledgeDocument } from "../src/api/knowledge";

it("shares active readers only until their last abort, never across identities or pages", async () => {
  const load = vi.fn((signal: AbortSignal) => new Promise<void>((_resolve, reject) => {
    signal.addEventListener("abort", () => reject(signal.reason), { once: true });
  }));
  const a = new AbortController();
  const b = new AbortController();
  const first = sharedRead(["history", "A", 1], a.signal, load);
  const second = sharedRead(["history", "A", 1], b.signal, load);
  const other = sharedRead(["history", "A", 2], b.signal, load);
  invalidateIdentity();
  const changed = sharedRead(["history", "A", 1], b.signal, load);
  expect(load).toHaveBeenCalledTimes(3);
  a.abort();
  expect(load.mock.calls[0][0].aborted).toBe(false);
  b.abort();
  expect(load.mock.calls.every(([signal]) => signal.aborted)).toBe(true);
  const results = await Promise.allSettled([first, second, other, changed]);
  expect(results.map(result => result.status)).toEqual(["rejected", "rejected", "rejected", "rejected"]);
});

it.each(["skill", "knowledge"])("releases the %s download even when the browser refuses the click", async kind => {
  vi.useFakeTimers();
  const signal = new AbortController().signal;
  const fetch = vi.fn(async () => new Response("data"));
  const revoke = vi.fn();
  const name = vi.fn();
  vi.stubGlobal("fetch", fetch);
  vi.stubGlobal("URL", class extends URL {
    static createObjectURL() { return "blob:fixture"; }
    static revokeObjectURL = revoke;
  });
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
    name(this.download);
    throw new Error("blocked");
  });
  try {
    const pending = kind === "skill" ? downloadSkill("示例", { userId: "u", scope: "user" }, signal)
      : knowledgeApi.download("k", { id: "d", display_name: "资料.pdf" } as KnowledgeDocument, signal);
    await expect(pending).rejects.toThrow("blocked");
    expect(fetch).toHaveBeenCalledWith(expect.any(String), expect.objectContaining({ signal }));
    expect(name).toHaveBeenCalledWith(kind === "skill" ? "示例.zip" : "资料.pdf");
    expect(document.querySelector('a[href="blob:fixture"]')).toBeNull();
    vi.advanceTimersByTime(1000);
    expect(revoke).toHaveBeenCalledWith("blob:fixture");
  } finally {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  }
});
