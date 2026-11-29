import { App, Button, Form, Input, Modal, Tabs, Tooltip } from "antd";
import { useEffect, useState } from "react";
import { updateProfile } from "../api/auth";
import { apiRequest } from "../api/client";
import { avatarStyle, userInitials } from "../lib/format";
import { Icon } from "./Icon";
import { PasswordFields } from "./PasswordFields";

type SettingsTab = "profile" | "security" | "agreements";
type SavingKind = "nickname" | "password" | null;

function resolveStatusMeta(accountStatus?: string): { label: string; tone: "success" | "error" | "muted" } {
  if (accountStatus === "active") return { label: "正常", tone: "success" };
  if (accountStatus === "deleted") return { label: "已删除", tone: "error" };
  return { label: "暂不可用", tone: "muted" };
}

function ProfileTabContent({
  savedName,
  saving,
  onStartSave,
  onFinishSave,
  onNameSaved,
}: {
  savedName: string;
  saving: SavingKind;
  onStartSave: () => void;
  onFinishSave: () => void;
  onNameSaved: (name: string) => Promise<void>;
}) {
  const [profileForm] = Form.useForm<{ user_name_zh: string }>();
  const [draftName, setDraftName] = useState(savedName);
  const { message } = App.useApp();
  const normalizedName = draftName.trim();
  const nicknameLength = Array.from(normalizedName).length;
  const canSaveNickname = normalizedName !== savedName && nicknameLength >= 1 && nicknameLength <= 20;

  useEffect(() => {
    setDraftName(savedName);
    profileForm.setFieldsValue({ user_name_zh: savedName });
  }, [savedName, profileForm]);

  return (
    <div className="account-settings-pane">
      <div className="account-settings-section-head">
        <h3 className="account-settings-section-title">修改用户昵称</h3>
        <p className="account-settings-section-hint">昵称需为 1～20 个字，修改后立即更新显示。</p>
      </div>
      <Form<{ user_name_zh: string }>
        form={profileForm}
        name="account-profile"
        layout="vertical"
        requiredMark={false}
        initialValues={{ user_name_zh: savedName }}
        disabled={saving !== null}
        onValuesChange={(changed) => {
          if ("user_name_zh" in changed) setDraftName(String(changed.user_name_zh ?? ""));
        }}
        onFinish={async ({ user_name_zh }) => {
          if (saving || !canSaveNickname) return;
          onStartSave();
          try {
            const result = await updateProfile({ user_name_zh: user_name_zh.trim() });
            setDraftName(result.user_name_zh);
            profileForm.setFieldsValue({ user_name_zh: result.user_name_zh });
            await onNameSaved(result.user_name_zh);
            message.success("昵称已修改");
          } catch (err) {
            message.error(err instanceof Error ? err.message : "修改昵称失败");
          } finally {
            onFinishSave();
          }
        }}
      >
        <div className="account-settings-field-group">
          <label htmlFor="account-nickname-input" className="account-settings-field-label">
            用户昵称
          </label>
          <div className="account-settings-nickname-row">
            <Form.Item
              name="user_name_zh"
              className="account-settings-nickname-item"
              rules={[
                { required: true, whitespace: true, message: "请输入用户昵称" },
                { validator: (_, value: string) => Array.from((value || "").trim()).length <= 20
                  ? Promise.resolve() : Promise.reject(new Error("昵称最多 20 个字")) },
              ]}
            >
              <Input id="account-nickname-input" placeholder="请输入用户昵称" />
            </Form.Item>
            <Button
              type="primary"
              htmlType="submit"
              className="account-settings-nickname-submit"
              loading={saving === "nickname"}
              disabled={saving !== null || !canSaveNickname}
            >
              保存昵称
            </Button>
          </div>
        </div>
      </Form>

    </div>
  );
}

function SecurityTabContent({
  userId,
  phoneTail,
  canBindPhone,
  smsLogin,
  saving,
  onBindPhone,
  onStartSave,
  onFinishSave,
}: {
  userId: string;
  phoneTail?: string;
  canBindPhone?: boolean;
  smsLogin?: boolean;
  saving: SavingKind;
  onBindPhone?: () => void;
  onStartSave: () => void;
  onFinishSave: () => void;
}) {
  const [passwordForm] = Form.useForm<{ current_password: string; password: string; confirm_password: string }>();
  const { message } = App.useApp();
  const currentPassword = Form.useWatch("current_password", passwordForm);
  const newPassword = Form.useWatch("password", passwordForm);
  const confirmPassword = Form.useWatch("confirm_password", passwordForm);

  const phoneText = phoneTail ? `已绑定（尾号 ${phoneTail}）` : phoneTail === "" ? "未绑定" : "暂不可用";
  const phoneHint = phoneTail
    ? smsLogin
      ? "已可用于短信验证码登录及找回密码"
      : "当前账号已绑定手机号"
    : phoneTail === ""
      ? canBindPhone && onBindPhone
        ? "绑定后可用于短信验证码登录及找回密码"
        : userId === "admin"
          ? "内置管理员账号仅使用密码登录，不支持绑定手机号"
          : smsLogin === false
            ? "当前未开启短信登录服务"
            : "暂未绑定手机号"
      : "未能获取手机号绑定状态";

  return (
    <div className="account-settings-pane">
      <section className="account-settings-security-card" aria-label="手机号绑定">
        <div className="account-settings-security-copy">
          <div className="account-settings-security-title-row">
            <span className="account-settings-security-label">手机号</span>
            <span className="account-settings-security-value">{phoneText}</span>
          </div>
          <p className="account-settings-security-hint">{phoneHint}</p>
        </div>
        <div className="account-settings-security-action">
          {phoneTail ? (
            <span className="account-status-pill is-success">已绑定</span>
          ) : canBindPhone && onBindPhone ? (
            <Button className="action-secondary" disabled={saving !== null} onClick={onBindPhone}>
              绑定手机号
            </Button>
          ) : null}
        </div>
      </section>

      <section className="account-settings-section" aria-label="修改密码">
        <div className="account-settings-section-head">
          <h3 className="account-settings-section-title">修改密码</h3>
          <p className="account-settings-section-hint">密码需为 5～128 个字符，修改后当前登录状态保持有效。</p>
        </div>
        <Form
          form={passwordForm}
          name="account-password"
          clearOnDestroy
          layout="vertical"
          requiredMark={false}
          validateTrigger="onSubmit"
          disabled={saving !== null}
          onFinish={async (values) => {
            if (saving) return;
            onStartSave();
            try {
              await apiRequest("/api/auth/password", { method: "POST", body: values });
              passwordForm.resetFields();
              message.success("密码已修改");
            } catch (err) {
              message.error(err instanceof Error ? err.message : "修改密码失败");
            } finally {
              onFinishSave();
            }
          }}
        >
          <Form.Item name="current_password" label="原密码" rules={[{ required: true, message: "请输入原密码" }]}>
            <Input.Password autoComplete="current-password" maxLength={128} />
          </Form.Item>
          <PasswordFields rejectCurrentPassword />
          <div className="account-settings-form-actions">
            <Button type="primary" htmlType="submit" loading={saving === "password"} disabled={!currentPassword || !newPassword || !confirmPassword}>
              保存密码
            </Button>
          </div>
        </Form>
      </section>
    </div>
  );
}

export function AccountSettingsDialog({
  open, userId, currentName, tenantName, accountStatus, phoneTail,
  canBindPhone, smsLogin, onBindPhone, onClose, afterClose, onSaved,
}: {
  open: boolean;
  userId: string;
  currentName: string;
  tenantName?: string;
  accountStatus?: string;
  phoneTail?: string;
  canBindPhone?: boolean;
  smsLogin?: boolean;
  onBindPhone?: () => void;
  onClose: () => void;
  afterClose?: () => void;
  onSaved: (name: string) => Promise<void> | void;
}) {
  const [activeTab, setActiveTab] = useState<SettingsTab>("profile");
  const [savedName, setSavedName] = useState(currentName);
  const [saving, setSaving] = useState<SavingKind>(null);
  const { message } = App.useApp();

  useEffect(() => {
    if (!open) return;
    setActiveTab("profile");
  }, [open, userId]);

  useEffect(() => {
    if (!open) return;
    setSavedName(currentName);
  }, [open, currentName]);

  const displayName = savedName.trim() || userId || "当前用户";
  const statusMeta = resolveStatusMeta(accountStatus);

  async function copyValue(value: string, label: string) {
    if (!value || !navigator.clipboard?.writeText) return;
    try {
      await navigator.clipboard.writeText(value);
      message.success(`已复制${label}`);
    } catch {
      message.error(`复制${label}失败`);
    }
  }

  return (
    <Modal
      open={open}
      title="账号设置"
      width={520}
      centered
      footer={null}
      destroyOnHidden
      className="account-settings-modal"
      afterClose={afterClose}
      onCancel={() => { if (!saving) onClose(); }}
    >
      <div className="account-settings-hero">
        <span className="account-settings-avatar" style={avatarStyle(userId)} aria-hidden="true">
          {userInitials(displayName, userId)}
        </span>
        <div className="account-settings-hero-copy">
          <div className="account-settings-hero-title-row">
            <span className="account-settings-hero-name">{displayName}</span>
            <span className={`account-status-pill is-${statusMeta.tone}`} aria-label={`账号状态：${statusMeta.label}`}>
              <span className="account-status-dot" aria-hidden="true" />
              {statusMeta.label}
            </span>
          </div>
          <div className="account-settings-hero-meta">
            <span className="account-settings-hero-meta-label">用户 ID</span>
            <code className="account-settings-code">{userId}</code>
            {userId ? (
              <Tooltip title="复制用户 ID">
                <button
                  type="button"
                  className="account-copy-btn"
                  aria-label="复制用户 ID"
                  onClick={() => void copyValue(userId, "用户 ID")}
                >
                  <Icon name="copy" size={14} />
                </button>
              </Tooltip>
            ) : null}
          </div>
          <div className="account-settings-hero-meta">
            <span className="account-settings-hero-meta-label">所属租户</span>
            <span>{tenantName || "暂不可用"}</span>
          </div>
        </div>
      </div>

      <Tabs
        className="account-settings-tabs"
        destroyOnHidden
        activeKey={activeTab}
        onChange={(key) => {
          if (!saving) setActiveTab(key as SettingsTab);
        }}
        items={[
          {
            key: "profile",
            label: "基本信息",
            disabled: saving !== null && activeTab !== "profile",
            children: (
              <ProfileTabContent
                savedName={savedName}
                saving={saving}
                onStartSave={() => setSaving("nickname")}
                onFinishSave={() => setSaving(null)}
                onNameSaved={async (name) => {
                  setSavedName(name);
                  await Promise.resolve(onSaved(name)).catch(() => undefined);
                }}
              />
            ),
          },
          {
            key: "security",
            label: "账号安全",
            disabled: saving !== null && activeTab !== "security",
            children: (
              <SecurityTabContent
                userId={userId}
                phoneTail={phoneTail}
                canBindPhone={canBindPhone}
                smsLogin={smsLogin}
                saving={saving}
                onBindPhone={onBindPhone}
                onStartSave={() => setSaving("password")}
                onFinishSave={() => setSaving(null)}
              />
            ),
          },
          {
            key: "agreements",
            label: "协议与政策",
            disabled: saving !== null && activeTab !== "agreements",
            children: (
              <div className="account-settings-agreements">
                <div className="account-settings-agreement-row">
                  <span>用户协议</span>
                  <a href="/terms" target="_blank" rel="noreferrer" aria-label="查看用户协议">查看</a>
                </div>
                <div className="account-settings-agreement-row">
                  <span>隐私政策</span>
                  <a href="/privacy" target="_blank" rel="noreferrer" aria-label="查看隐私政策">查看</a>
                </div>
              </div>
            ),
          },
        ]}
      />
    </Modal>
  );
}
