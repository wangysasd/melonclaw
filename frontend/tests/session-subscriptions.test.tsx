import { useSyncExternalStore } from "react";
import { act, render } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { createSessionStore, type Scope } from "../src/state/sessionStore";
import { getAuthConfig, getAuthSession } from "../src/api/auth";
import { invalidateIdentity } from "../src/api/authLifecycle";

it("isolates 100 run transitions from identity, shell, directory and sidebar", () => {
  const store = createSessionStore("member");
  const renders = { all: 0, identity: 0, shell: 0, directory: 0, workspace: 0 };
  function Reader({ scope }: { scope: Scope }) {
    useSyncExternalStore(store.subscribe, () => store.snapshot(scope));
    renders[scope]++;
    return null;
  }
  const view = render(<>{(Object.keys(renders) as Scope[]).map(scope => <Reader key={scope} scope={scope} />)}</>);
  try {
    for (let i = 0; i < 100; i++) {
      act(() => store.dispatch({ type: "runStatus", runStatus: i % 2 ? "waiting" : "thinking" }));
    }
    expect(renders).toEqual({ all: 101, identity: 1, shell: 1, directory: 1, workspace: 1 });
  } finally { view.unmount(); }
});

it.each([getAuthConfig, getAuthSession])("shares authentication read #%# until identity changes", async read => {
  const fetch = vi.fn(async () => new Response("{}"));
  vi.stubGlobal("fetch", fetch);
  try {
    const first = read();
    expect(read()).toBe(first);
    invalidateIdentity();
    const second = read();
    expect(second).not.toBe(first);
    await Promise.all([first, second]);
    expect(fetch).toHaveBeenCalledTimes(2);
  } finally { vi.unstubAllGlobals(); }
});
