import { AccountSettingsDialog } from "./AccountSettingsDialog";
import { BindPhoneDialog } from "./BindPhoneDialog";
import { logout } from "../api/auth";
import { readBindDraft } from "../lib/loginDraft";
import { App as AntdApp } from "antd";
import { Dropdown, Tooltip } from "antd";
import { useEffect, useRef, useState } from "react";
import { useSession } from "../state/session";
import { avatarStyle, userInitials } from "../lib/format";
import { Icon } from "./Icon";
import { UserPicker } from "./UserPicker";
import { ToolCatalogDialog } from "./ToolCatalogDialog";

export type WorkspaceView = "knowledge" | "chat" | "tasks" | "resources" | "admin" | "reports";

function accountMenuContainer(trigger: HTMLElement) {
  return trigger.parentElement ?? document.body;
}

export function GlobalNav({ view, onHome, onResources, onAdmin, onTasks, onKnowledge, onFeedback }: {
  view: WorkspaceView;
  onHome: () => void;
  onTasks?: () => void;
  onKnowledge?: () => void;
  onResources: () => void;
  onAdmin?: () => void;
  onFeedback?: () => void;
}) {
  const session = useSession("directory");
  const { message } = AntdApp.useApp();
  const avatarButton = useRef<HTMLButtonElement>(null);
  const skipNextAvatarFocus = useRef(false);
  const focusAvatar = () => avatarButton.current?.focus({ preventScroll: true });
  const [accountMenuOpen, setAccountMenuOpen] = useState(false);
  const [accountSettingsOpen, setAccountSettingsOpen] = useState(false);
  const [phoneOpen, setPhoneOpen] = useState(false);
  const { account, smsLogin } = session;
  const { phone_tail: phoneTail, permissions } = account;
  const canBindPhone = permissions.bind_phone;
  const [statusOpen, setStatusOpen] = useState(false);
  useEffect(() => {
    if (canBindPhone && readBindDraft(session.userId)) setPhoneOpen(true);
  }, [canBindPhone, session.userId]);
  const phoneItem = smsLogin && phoneTail
    ? { key: "phone", disabled: true, label: `手机尾号 ${phoneTail}` }
    : canBindPhone ? { key: "phone", label: "绑定手机号" } : null;
  const fullName = account.user_name_zh || session.userId;
  const ready = session.status?.status === "ready";
  const statusLabel = !session.status ? "系统状态：加载中" : ready ? "系统状态：就绪" : "系统状态：需要检查配置";
  return (
    <>
      <nav className="global-nav" aria-label="全局导航">
        <Tooltip title="Home" placement="right" trigger={["hover", "focus"]}>
          <button className={`global-nav-button${view === "chat" ? " is-active" : ""}`} aria-label="Home" aria-current={view === "chat" ? "page" : undefined} onClick={onHome}>
            <Icon name={view === "chat" ? "home-filled" : "home"} size={20} />
          </button>
        </Tooltip>
        <Tooltip title="定时任务" placement="right">
          <button className={`global-nav-button${view === "tasks" ? " is-active" : ""}`} aria-label="定时任务" aria-current={view === "tasks" ? "page" : undefined} onClick={onTasks}>
            <Icon name={view === "tasks" ? "alarm-clock-filled" : "alarm-clock"} size={20} />
          </button>
        </Tooltip>
        <Tooltip title="拓展" placement="right" trigger={["hover", "focus"]}>
          <button className={`global-nav-button${view === "resources" ? " is-active" : ""}`} aria-label="拓展" aria-current={view === "resources" ? "page" : undefined} onClick={onResources}>
            <Icon name={view === "resources" ? "blocks-filled" : "blocks"} size={20} />
          </button>
        </Tooltip>
        <Tooltip title="知识库" placement="right"><button className={`global-nav-button${view === "knowledge" ? " is-active" : ""}`} aria-label="知识库" aria-current={view === "knowledge" ? "page" : undefined} onClick={onKnowledge}><Icon name={view === "knowledge" ? "knowledge-books-filled" : "knowledge-books"} size={20} /></button></Tooltip>
        <div className="global-nav-footer" onKeyDownCapture={(event) => {
          if (event.key !== "Escape" || !accountMenuOpen) return;
          if (event.target !== avatarButton.current && !(event.target instanceof Element && event.target.closest(".current-user-menu"))) return;
          event.stopPropagation();
          setAccountMenuOpen(false);
          focusAvatar();
        }}>
          {permissions.manage_system ? <Tooltip title="系统管理" placement="right"><button className={`global-nav-button${view === "admin" ? " is-active" : ""}`} aria-label="系统管理" onClick={onAdmin}><Icon name="users" size={20} /></button></Tooltip> : null}
          <UserPicker />
          <Tooltip title={statusLabel} placement="right" trigger={["hover", "focus"]}>
            <button className="global-nav-button" aria-label={statusLabel} aria-haspopup="dialog" aria-expanded={statusOpen} onClick={() => setStatusOpen(true)}>
              <Icon name={ready ? "shield-check" : session.status ? "circle-alert" : "loader-circle"} size={20} />
              <span className={`global-status-dot${ready ? " is-ready" : ""}`} />
            </button>
          </Tooltip>
          <Tooltip title={`当前用户：${fullName}`} placement="right" trigger={["hover", "focus"]}>
            <Dropdown
              autoFocus
              destroyOnHidden
              open={accountMenuOpen}
              onOpenChange={setAccountMenuOpen}
              trigger={["click"]}
              placement="rightBottom"
              getPopupContainer={accountMenuContainer}
              classNames={{ root: "current-user-menu" }}
              styles={{ root: { left: "calc(100% + 4px)", right: "auto", top: "auto", bottom: 0 } }}
              menu={{
                selectable: false,
                onClick: ({ key }) => {
                  if (key === "account-settings") setAccountSettingsOpen(true);
                  if (key === "phone" && !phoneTail) setPhoneOpen(true);
                  if (key === "logout") void logout().catch((err) => message.error(err instanceof Error ? err.message : "登出失败"));
                },
                items: [
                  { key: "name", className: "current-user-menu-profile", label: <span className="current-user-profile">
                    <span className="user-avatar" style={avatarStyle(session.userId)}>{userInitials(fullName, session.userId)}</span>
                    <span className="current-user-name">{fullName}</span>
                  </span> },
                  { type: "divider" },
                  ...(phoneItem ? [phoneItem] : []),
                  { key: "account-settings", label: "账号设置" },
                  { key: "reports", label: "意见反馈", onClick: onFeedback },
                  { key: "logout", icon: <Icon name="log-out" size={16} />, label: "登出" },
                ],
              }}
            >
              <button ref={avatarButton} type="button" className="global-nav-button" aria-label={`当前用户：${fullName}`} aria-haspopup="menu" aria-expanded={accountMenuOpen}>
                <span className="user-avatar" style={avatarStyle(session.userId)}>{userInitials(fullName, session.userId)}</span>
              </button>
            </Dropdown>
          </Tooltip>
        </div>
      </nav>
      <AccountSettingsDialog
        open={accountSettingsOpen}
        userId={session.userId}
        tenantName={account.tenant_name_zh}
        accountStatus={account.tenant_status}
        phoneTail={phoneTail}
        smsLogin={smsLogin}
        canBindPhone={canBindPhone}
        onBindPhone={canBindPhone ? () => {
          skipNextAvatarFocus.current = true;
          setAccountSettingsOpen(false);
          setPhoneOpen(true);
        } : undefined}
        currentName={fullName}
        onClose={() => setAccountSettingsOpen(false)}
        afterClose={() => {
          if (skipNextAvatarFocus.current) {
            skipNextAvatarFocus.current = false;
            return;
          }
          focusAvatar();
        }}
        onSaved={() => session.refreshUsers()}
      />
      {phoneOpen && canBindPhone ? <BindPhoneDialog userId={session.userId} onClose={() => setPhoneOpen(false)} onBound={() => void session.refreshUsers()} /> : null}
      <ToolCatalogDialog skillsLoading={session.skillsLoading} knownSkills={session.skillsError ? undefined : session.skills} open={statusOpen} userId={session.userId} status={session.status} modelOptions={session.modelOptions} onClose={() => setStatusOpen(false)} />
    </>
  );
}
