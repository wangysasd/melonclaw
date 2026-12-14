// 仅认证模块与登录边界订阅，跨标签通信仍走 storage。
export const authEvents = new EventTarget();
let generation = 0;
export const authGeneration = () => generation;
export function invalidateIdentity() { generation++; }
authEvents.addEventListener("melonclaw-auth-expired", invalidateIdentity);
authEvents.addEventListener("melonclaw-auth-change", invalidateIdentity);

export function sharedIdentityRead<T>(load: () => Promise<T>) {
  let current: { generation: number; promise: Promise<T> } | undefined;
  return () => {
    if (current?.generation === generation) return current.promise;
    const promise = load().finally(() => {
      if (current?.promise === promise) current = undefined;
    });
    current = { generation, promise };
    return promise;
  };
}
