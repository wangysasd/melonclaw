import { authEvents } from "../api/authLifecycle";
import { useCallback, useEffect, useRef, useState } from "react";
import { App } from "antd";
import { getAuthSession, type AuthUser } from "../api/auth";
import { listDevUsers } from "../api/client";
import type { DevUser } from "../types/api";

/** 目录只用于开发切换器，工作台不依赖它判断身份或权限。 */
export function useSessionAccount(initialUser: AuthUser) {
  const [account, setAccount] = useState(initialUser);
  const [users, setUsers] = useState<DevUser[]>([]);
  const { message } = App.useApp();
  const latest = useRef(0);
  const refreshUsers = useCallback(async () => {
    const version = ++latest.current;
    try {
      const current = await getAuthSession();
      if (version !== latest.current) return;
      if (current.user_id !== initialUser.user_id) {
        authEvents.dispatchEvent(new Event("melonclaw-auth-expired"));
        return;
      }
      if (!current.permissions.switch_user) setUsers([]);
      setAccount(current);
    } catch (error) {
      if (version === latest.current) message.error(error instanceof Error ? error.message : "账号刷新失败");
    }
  }, [initialUser.user_id, message]);

  useEffect(() => () => { ++latest.current; }, []);
  useEffect(() => {
    if (!account.permissions.switch_user) return;
    const controller = new AbortController();
    void listDevUsers(controller.signal).then(({ items }) => {
      if (!controller.signal.aborted) setUsers(items);
    }).catch(() => {
      if (controller.signal.aborted) return;
      setUsers([]);
      message.error("无法加载开发用户，请刷新后重试。");
    });
    return () => controller.abort();
  }, [account, message]);

  return { account, users, refreshUsers };
}
