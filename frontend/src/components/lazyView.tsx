import { useEffect, useState, type ComponentType, type ReactNode } from "react";

/** 只捕获模块获取失败。重试不复用拒绝的 Promise，外层会话和草稿保持挂载。 */
export function lazyView<P extends object>(
  name: string,
  load: () => Promise<{ default: ComponentType<P> }>,
  fallback?: (props: P) => ReactNode,
) {
  let loaded: ComponentType<P> | undefined;
  let pending: ReturnType<typeof load> | undefined;

  return function DeferredView(props: P) {
    const [View, setView] = useState(() => loaded);
    const [attempt, setAttempt] = useState(0);
    const [failed, setFailed] = useState(false);
    useEffect(() => {
      if (View) return;
      let disposed = false;
      pending ??= load().finally(() => { pending = undefined; });
      void pending.then(module => {
        loaded = module.default;
        if (!disposed) setView(() => module.default);
      }, () => {
        if (!disposed) setFailed(true);
      });
      return () => { disposed = true; };
    }, [attempt, View]);
    if (View) return <View {...props} />;
    if (!failed) return <div role="status">正在加载{name}…</div>;
    return <section role="alert" className="view-load-error">
      {fallback?.(props)}
      <span>{name}加载失败，请检查网络连接。</span>
      <button type="button" onClick={() => { setFailed(false); setAttempt(attempt + 1); }}>重试加载</button>
      {attempt > 0 && <button type="button" onClick={() => window.location.reload()}>刷新页面</button>}
    </section>;
  };
}
