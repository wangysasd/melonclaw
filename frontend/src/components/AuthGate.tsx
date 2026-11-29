import { Button, Spin } from "antd";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { ApiError } from "../api/client";
import { ACCESS_TOKEN_STORAGE, AUTH_EVENT, AUTH_STORAGE, getAuthConfig, getAuthSession, setRequestUser, type AuthUser } from "../api/auth";
import { AssistantNameContext } from "../state/assistantName";
import { Icon } from "./Icon";
import { LoginPage } from "./LoginPage";

export function AuthGate({ children }: { children: (user: AuthUser) => ReactNode }) {
  const [assistantName, setAssistantName] = useState("");
  const [user, setUser] = useState<AuthUser | null>(null);
  const [checking, setChecking] = useState(true);
  const [unavailable, setUnavailable] = useState(false);
  const sequence = useRef(0);
  const refresh = useCallback(async () => {
    const version = ++sequence.current;
    setChecking(true); setUser(null); setRequestUser("");
    try {
      const config = await getAuthConfig();
      if (sequence.current !== version) return;
      setAssistantName(config.assistant_name);
      const current = await getAuthSession();
      if (sequence.current !== version) return;
      setUnavailable(false);
      setRequestUser(current.user_id); setUser(current);
    } catch (err) {
      if (sequence.current !== version) return;
      setUnavailable(!(err instanceof ApiError && err.status === 401));
    } finally { if (sequence.current === version) setChecking(false); }
  }, []);
  useEffect(() => {
    void refresh();
    const changed = () => void refresh();
    const storage = (event: StorageEvent) => { if (event.key === AUTH_STORAGE || event.key === ACCESS_TOKEN_STORAGE) changed(); };
    const expired = () => { ++sequence.current; setUser(null); setRequestUser(""); setUnavailable(false); setChecking(false); };
    window.addEventListener(AUTH_EVENT, changed);
    window.addEventListener("storage", storage);
    window.addEventListener("melonclaw-auth-expired", expired);
    window.addEventListener("pageshow", changed);
    return () => {
      // Invalidate pending session reads after unmount.
      // eslint-disable-next-line react-hooks/exhaustive-deps
      ++sequence.current;
      window.removeEventListener(AUTH_EVENT, changed);
      window.removeEventListener("storage", storage);
      window.removeEventListener("melonclaw-auth-expired", expired);
      window.removeEventListener("pageshow", changed);
    };
  }, [refresh]);
  if (unavailable) return (
    <main className="login-page login-status-page">
      <section className="login-status-card" aria-labelledby="login-status-title">
        <span className="login-status-icon"><Icon name="circle-alert" size={24} /></span>
        <div role="status">
          <h1 id="login-status-title">服务暂不可用</h1>
          <p>请稍后重试。</p>
        </div>
        <Button type="primary" loading={checking} aria-busy={checking} onClick={() => void refresh()}>重新连接</Button>
      </section>
    </main>
  );
  if (checking) return <main className="login-page login-status-page"><Spin aria-label="正在检查登录" /></main>;
  return <AssistantNameContext.Provider value={assistantName}>{user ? children(user) : <LoginPage />}</AssistantNameContext.Provider>;
}
