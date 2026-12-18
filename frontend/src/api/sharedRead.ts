import { authGeneration } from "./authLifecycle";

type Read = { request: Promise<unknown>; controller: AbortController; readers: number };
const pending = new Map<string, Read>();

/** 仅合并在途 GET。最后一个读者离开才取消底层请求。 */
export function sharedRead<T>(parts: unknown[], signal: AbortSignal, load: (signal: AbortSignal) => Promise<T>): Promise<T> {
  signal.throwIfAborted();
  const key = JSON.stringify([authGeneration(), ...parts]);
  let read = pending.get(key);
  if (!read) {
    const controller = new AbortController();
    const request = load(controller.signal).finally(() => {
      if (pending.get(key)?.controller === controller) pending.delete(key);
    });
    read = { request, controller, readers: 0 };
    pending.set(key, read);
  }
  const entry = read;
  entry.readers++;
  const release = () => {
    if (--entry.readers === 0 && pending.get(key) === entry) {
      pending.delete(key);
      entry.controller.abort();
    }
  };
  signal.addEventListener("abort", release, { once: true });
  return (entry.request as Promise<T>).finally(() => {
    signal.removeEventListener("abort", release);
  });
}
