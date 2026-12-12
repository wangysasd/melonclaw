import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { App as AntdApp, Button, Checkbox, Dropdown, Input, Modal, Segmented, Select, Switch, Tooltip } from "antd";
import { QuestionCircleOutlined } from "@ant-design/icons";

import {
  apiRequest,
  createModel,
  createProvider,
  deleteModel,
  deleteMyProviderKey,
  deleteProvider,
  fetchRemoteModels,
  listManageableModels,
  listManageableProviders,
  setMyProviderKey,
  testProviderConnection,
  updateModel,
  updateProvider,
} from "../api/client";
import type { ManageableModel, ManageableProvider } from "../types/api";
import { ChatModelSettingsEditor, ContextWindowInput, DEFAULT_CONTEXT_WINDOW } from "./ModelContextWindow";
import { Icon } from "./Icon";
import { deleteConfirmation } from "./deleteConfirmation";
import { getProviderAvatar } from "./providerIcons";

interface Notify {
  success: (content: string) => void;
  error: (content: string) => void;
}

type ModelPurpose = "chat" | "document_parser";

const PROVIDER_TYPE_OPTIONS = [
  { value: "openai_compatible", label: "OpenAI Completions API" },
  { value: "anthropic", label: "Anthropic Messages API" },
];

// Protocol endpoints confirmed for both types in the supplied provider table.
const PROVIDER_PROTOCOL_URLS: Record<string, { openai_compatible: string; anthropic: string }> = {
  deepseek: { openai_compatible: "https://api.deepseek.com", anthropic: "https://api.deepseek.com/anthropic" },
  "alibaba-cn": { openai_compatible: "https://dashscope.aliyuncs.com/compatible-mode/v1", anthropic: "https://dashscope.aliyuncs.com/apps/anthropic" },
  alibaba: { openai_compatible: "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", anthropic: "https://dashscope-intl.aliyuncs.com/apps/anthropic" },
  "alibaba-coding-plan-cn": { openai_compatible: "https://coding.dashscope.aliyuncs.com/v1", anthropic: "https://coding.dashscope.aliyuncs.com/apps/anthropic" },
  "alibaba-coding-plan": { openai_compatible: "https://coding-intl.dashscope.aliyuncs.com/v1", anthropic: "https://coding-intl.dashscope.aliyuncs.com/apps/anthropic" },
  "kimi-for-coding": { openai_compatible: "https://api.kimi.com/coding/v1", anthropic: "https://api.kimi.com/coding" },
  zhipuai: { openai_compatible: "https://open.bigmodel.cn/api/paas/v4", anthropic: "https://open.bigmodel.cn/api/anthropic" },
  "zhipuai-coding-plan": { openai_compatible: "https://open.bigmodel.cn/api/coding/paas/v4", anthropic: "https://open.bigmodel.cn/api/anthropic" },
  zai: { openai_compatible: "https://api.z.ai/api/paas/v4", anthropic: "https://api.z.ai/api/anthropic" },
  "zai-coding-plan": { openai_compatible: "https://api.z.ai/api/coding/paas/v4", anthropic: "https://api.z.ai/api/anthropic" },
  xiaomi: { openai_compatible: "https://api.xiaomimimo.com/v1", anthropic: "https://api.xiaomimimo.com/anthropic" },
  "xiaomi-token-plan-cn": { openai_compatible: "https://token-plan-cn.xiaomimimo.com/v1", anthropic: "https://token-plan-cn.xiaomimimo.com/anthropic" },
  "moonshotai-cn": { openai_compatible: "https://api.moonshot.cn/v1", anthropic: "https://api.moonshot.cn/anthropic" },
  "minimax-cn": { openai_compatible: "https://api.minimaxi.com/v1", anthropic: "https://api.minimaxi.com/anthropic" },
  openrouter: { openai_compatible: "https://openrouter.ai/api/v1", anthropic: "https://openrouter.ai/api" },
};

// The table has no confirmed Anthropic endpoint for these system templates.
const NO_ANTHROPIC_PRESET = new Set([
  "openai", "moonshotai", "minimax", "modelscope", "opencode", "opencode-go",
  "siliconflow-cn", "siliconflow",
]);

interface ModelSectionProps {
  purpose?: ModelPurpose;
  userId: string;
  isAdmin: boolean;
  notify: Notify;
  onChanged?: () => void;
}

function parseJsonObject(value: string, label: string): Record<string, unknown> {
  let parsed: unknown;
  try { parsed = JSON.parse(value); } catch { throw new Error(`${label}必须是有效的 JSON 对象`); }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error(`${label}必须是 JSON 对象`);
  return parsed as Record<string, unknown>;
}

function parseProviderHeaders(value: string): Record<string, string> | undefined {
  if (!value.trim()) return undefined;
  const headers = parseJsonObject(value, "请求头");
  if (Object.values(headers).some((item) => typeof item !== "string")) {
    throw new Error("请求头的值必须是字符串");
  }
  return headers as Record<string, string>;
}

/**
 * 模型供应商区：先配供应商，再进供应商配模型。
 * - 顶栏：搜索 + 新增供应商（仅 admin）+ 刷新；
 * - 分组：已启用大卡 / 未启用小卡；
 * - 点击卡片：admin 进供应商编辑弹窗，普通用户进“我的 Key”弹窗；
 * - 卡片 footer「管理模型」进模型管理弹窗（含远端拉取一键启用）。
 */
export function ModelSection({ userId, isAdmin, notify, onChanged, purpose = "chat" }: ModelSectionProps) {
  const { modal } = AntdApp.useApp();
  const [providers, setProviders] = useState<ManageableProvider[]>([]);
  const [models, setModels] = useState<ManageableModel[]>([]);
  const [loading, setLoading] = useState(false);
  const [search, setSearch] = useState("");
  const [editingKey, setEditingKey] = useState<string | "new" | null>(null);
  const [managingKey, setManagingKey] = useState<string | null>(null);
  const [myKeyProvider, setMyKeyProvider] = useState<ManageableProvider | null>(null);

  const reload = useCallback(async () => {
    setLoading(true);
    try {
      const [providerData, modelData] = await Promise.all([
        listManageableProviders({ userId }),
        listManageableModels({ userId, purpose }),
      ]);
      setProviders(providerData.items);
      setModels(modelData.items);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : String(error));
    } finally {
      setLoading(false);
    }
  }, [userId, notify, purpose]);

  useEffect(() => {
    void reload();
  }, [reload]);

  const filtered = useMemo(() => {
    const keyword = search.trim().toLowerCase();
    const list = keyword
      ? providers.filter((provider) =>
          [provider.display_name, provider.provider_key, provider.base_url]
            .filter(Boolean)
            .some((text) => text.toLowerCase().includes(keyword)),
        )
      : providers;
    return {
      enabled: list.filter((provider) => isAdmin ? provider.enabled : provider.has_my_key),
      disabled: list.filter((provider) => isAdmin ? !provider.enabled : !provider.has_my_key),
    };
  }, [providers, search, isAdmin]);

  const refreshAll = useCallback(async () => {
    await reload();
    onChanged?.();
  }, [reload, onChanged]);

  const openCard = (provider: ManageableProvider) => {
    if (isAdmin) {
      setEditingKey(provider.provider_key);
    } else {
      setMyKeyProvider(provider);
    }
  };

  return (
    <div className="resource-section">
      <div className="resource-actions skill-resource-actions">
        <Input
          allowClear
          placeholder="搜索供应商..."
          prefix={<Icon name="search" size={14} />}
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          className="skill-search"
        />
        <div className="skill-actions-trailing">
          {isAdmin ? <Button
            type="primary"
            icon={<Icon name="plus" size={14} />}
            onClick={() => setEditingKey("new")}
          >
            新增供应商
          </Button> : null}
          <Button className="action-secondary"
            icon={<Icon name="refresh-cw" size={14} />}
            loading={loading}
            aria-label="刷新供应商列表"
            onClick={() => void reload()}
          />
        </div>
      </div>
      <p className="resource-hint">
        {isAdmin
          ? "你建的供应商全局共享，默认给全员用"
          : "管理员共享的模型可直接使用；已启用仅表示你已配置自己的 API Key"}。目前仅支持 OpenAI API 兼容协议。
      </p>

      <ProviderGroup
        title={`已启用（${filtered.enabled.length}）`}
        providers={filtered.enabled}
        models={models}
        variant="full"
        onOpen={openCard}
        onManage={setManagingKey}
      />
      <ProviderGroup
        title={`未启用（${filtered.disabled.length}）`}
        providers={filtered.disabled}
        models={models}
        variant="mini"
        onOpen={openCard}
        onManage={setManagingKey}
      />
      {!loading && providers.length === 0 ? (
        <p className="resource-empty">还没有模型供应商，请由管理员添加。</p>
      ) : null}

      {editingKey !== null ? <ProviderModal
        key={`${userId}:${editingKey}`}
        providerKey={editingKey}
        providers={providers}
        userId={userId}
        isAdmin={isAdmin}
        notify={notify}
        modal={modal}
        onClose={() => setEditingKey(null)}
        onChanged={() => void refreshAll()}
      /> : null}
      <ModelManageModal
        key={`${purpose}:${managingKey ?? "closed"}`}
        purpose={purpose}
        providerKey={managingKey}
        providers={providers}
        models={models}
        userId={userId}
        isAdmin={isAdmin}
        notify={notify}
        onClose={() => setManagingKey(null)}
        onChanged={() => void refreshAll()}
      />
      {myKeyProvider ? (
        <MyKeyModal
          key={`${userId}:${myKeyProvider.provider_key}`}
          provider={myKeyProvider}
          userId={userId}
          notify={notify}
          onClose={() => setMyKeyProvider(null)}
          onChanged={() => void refreshAll()}
        />
      ) : null}
    </div>
  );
}

/* ---------- 卡片分组 ---------- */

function ProviderGroup({
  title,
  providers,
  models,
  variant,
  onOpen,
  onManage,
}: {
  title: string;
  providers: ManageableProvider[];
  models: ManageableModel[];
  variant: "full" | "mini";
  onOpen: (provider: ManageableProvider) => void;
  onManage: (providerKey: string) => void;
}) {
  if (providers.length === 0) return null;
  return (
    <section className="skill-group">
      <h2 className="skill-group-title">{title}</h2>
      <div className={`skill-card-grid provider-card-grid provider-card-grid-${variant}`}>
        {providers.map((provider) => (
          <ProviderCard
            key={provider.provider_key}
            provider={provider}
            models={models}
            variant={variant}
            onOpen={() => onOpen(provider)}
            onManage={() => onManage(provider.provider_key)}
          />
        ))}
      </div>
    </section>
  );
}

function ProviderCard({
  provider,
  models,
  variant,
  onOpen,
  onManage,
}: {
  provider: ManageableProvider;
  models: ManageableModel[];
  variant: "full" | "mini";
  onOpen: () => void;
  onManage: () => void;
}) {
  const count = provider.enabled_models_count;
  const providerModels = models.filter((item) => item.provider_key === provider.provider_key);
  const enabledModels = providerModels.filter((item) => item.enabled);
  const modelNames = enabledModels.map((item) => item.display_name).join("、");
  const avatar = getProviderAvatar(provider.provider_key);
  return (
    <article className={variant === "mini" ? "skill-card provider-card-mini" : "skill-card"}>
      <div
        className="skill-card-content"
        role="button"
        tabIndex={0}
        aria-label={`配置供应商：${provider.display_name}`}
        onClick={onOpen}
        onKeyDown={(event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            onOpen();
          }
        }}
      >
        <header className="skill-card-head provider-card-head">
          {avatar ? (
            <span
              className="provider-avatar has-logo"
              style={{ background: avatar.background }}
              aria-hidden
            >
              <img
                src={avatar.icon}
                alt=""
                loading="lazy"
                style={{
                  width: `${avatar.scale * 100}%`,
                  height: `${avatar.scale * 100}%`,
                  filter: avatar.filter,
                }}
              />
            </span>
          ) : (
            <span className="provider-avatar" aria-hidden>
              {provider.display_name.slice(0, 1).toUpperCase()}
            </span>
          )}
          <span className="skill-card-name" title={provider.display_name}>
            {provider.display_name}
          </span>
          {variant === "full" ? <span className="provider-dot is-on" /> : null}
        </header>
        <p className="skill-card-meta">
          {provider.provider_key}
        </p>
        {variant === "full" ? (
          <div className="provider-card-info">
            <div className="provider-card-row">
              <span className="provider-card-label">Base URL</span>
              <span className="provider-card-value" title={provider.base_url}>
                {provider.base_url}
              </span>
            </div>
            <div className="provider-card-row">
              <span className="provider-card-label">Model</span>
              <span className="provider-card-value" title={modelNames || undefined}>
                {modelNames || "暂无启用模型"}
              </span>
            </div>
          </div>
        ) : null}
      </div>
      {variant === "full" ? <footer className="skill-card-actions provider-card-actions">
        <Button
          className="provider-card-manage-button"
          size="small"
          type="text"
          icon={<Icon name="blocks" size={14} />}
          onClick={(event) => {
            event.stopPropagation();
            onManage();
          }}
        >
          管理模型（已启用 {count} 个）
        </Button>
      </footer> : null}
    </article>
  );
}

/* ---------- 供应商弹窗（仅管理员） ---------- */

function ProviderModal({
  providerKey,
  providers,
  userId,
  isAdmin,
  notify,
  modal,
  onClose,
  onChanged,
}: {
  providerKey: string | "new" | null;
  providers: ManageableProvider[];
  userId: string;
  isAdmin: boolean;
  notify: Notify;
  modal: ReturnType<typeof AntdApp.useApp>["modal"];
  onClose: () => void;
  onChanged: () => void;
}) {
  const editing = providerKey !== null && providerKey !== "new";
  const provider = editing
    ? providers.find((item) => item.provider_key === providerKey) ?? null
    : null;
  const [form, setForm] = useState({
    providerKey: "",
    displayName: "",
    providerType: "openai_compatible",
    baseUrl: "",
    apiKey: "",
    apiKeyEnv: "",
    requestHeaders: "{}",
    extraConfig: "{}",
    modelsEndpoint: "",
    enabled: true,
  });
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);

  useEffect(() => {
    if (provider) {
      setForm({
        providerKey: provider.provider_key,
        displayName: provider.display_name,
        providerType: provider.provider_type,
        baseUrl: provider.base_url,
        apiKey: "",
        apiKeyEnv: provider.api_key_env,
        requestHeaders: provider.has_request_headers ? "" : "{}",
        extraConfig: JSON.stringify(provider.extra_config, null, 2),
        modelsEndpoint: provider.models_endpoint ?? "",
        enabled: provider.enabled,
      });
    } else if (providerKey === "new") {
      setForm({
        providerKey: "",
        displayName: "",
        providerType: "openai_compatible",
        baseUrl: "",
        apiKey: "",
        apiKeyEnv: "",
        requestHeaders: "{}",
        extraConfig: "{}",
        modelsEndpoint: "",
        enabled: true,
      });
    }
  }, [provider, providerKey]);

  if (providerKey === null) return null;
  const isSystem = provider?.source_type === "system";
  const noAnthropicPreset = Boolean(isSystem && provider && NO_ANTHROPIC_PRESET.has(provider.provider_key));

  const save = async () => {
    setSaving(true);
    try {
      const headers = parseProviderHeaders(form.requestHeaders);
      const anthropic = form.providerType === "anthropic";
      const advanced = {
        apiKeyEnv: form.apiKeyEnv.trim(),
        requestHeaders: headers,
        extraConfig: anthropic ? {} : parseJsonObject(form.extraConfig, "扩展配置"),
      };
      if (providerKey === "new") {
        await createProvider({
          userId,
          ...advanced,
          providerKey: form.providerKey.trim(),
          scope: "global",
          displayName: form.displayName.trim(),
          providerType: form.providerType,
          baseUrl: form.baseUrl.trim(),
          apiKey: form.apiKey.trim() || null,
          modelsEndpoint: form.modelsEndpoint.trim() || null,
          enabled: form.enabled,
        });
        notify.success("已创建供应商");
      } else if (provider) {
        await updateProvider(provider.provider_key, {
          userId,
          ...advanced,
          enabled: form.enabled,
          displayName: form.displayName.trim() || undefined,
          providerType: form.providerType === "anthropic" ? "anthropic" : "openai_compatible",
          baseUrl: form.baseUrl.trim() || undefined,
          apiKey: form.apiKey.trim() ? form.apiKey.trim() : undefined,
          modelsEndpoint: form.modelsEndpoint.trim(),
        });
        notify.success("已保存供应商");
      }
      onClose();
      onChanged();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : String(error));
    } finally {
      setSaving(false);
    }
  };

  const testConnection = async () => {
    let requestHeaders: Record<string, string> | undefined;
    try {
      requestHeaders = parseProviderHeaders(form.requestHeaders);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : String(error));
      return;
    }
    setTesting(true);
    try {
      const result = await testProviderConnection({
        userId,
        providerKey: editing ? provider?.provider_key : undefined,
        providerType: form.providerType === "anthropic" ? "anthropic" : "openai_compatible",
        baseUrl: form.baseUrl.trim(),
        modelsEndpoint: form.modelsEndpoint.trim(),
        apiKey: form.apiKey.trim() || undefined,
        apiKeyEnv: form.apiKeyEnv.trim(),
        requestHeaders,
      });
      notify.success(`连接成功，可获取 ${result.model_count} 个模型。`);
    } catch (error) {
      notify.error(error instanceof Error ? error.message : String(error));
    } finally {
      setTesting(false);
    }
  };

  const remove = () => {
    if (!provider) return;
    modal.confirm({
      ...deleteConfirmation({
        title: "删除供应商？", name: provider.display_name,
        metadata: `供应商 ID：${provider.provider_key}`, icon: <Icon name="brain" size={24} />,
        description: "删除后无法恢复，需先删除其下模型。",
      }),
      onOk: () =>
        deleteProvider(provider.provider_key, { userId })
          .then(() => {
            notify.success("已删除");
            onClose();
            onChanged();
          })
          .catch((error: unknown) =>
            notify.error(error instanceof Error ? error.message : String(error)),
          ),
    });
  };

  return (
    <Modal
      open
      className="provider-edit-modal"
      title={editing ? "编辑供应商" : "新增供应商"}
      onCancel={() => { if (!saving && !testing) onClose(); }}
      closable={!saving && !testing}
      width={680}
      footer={
        <div className="provider-modal-footer">
          <Button
            className="action-secondary"
            disabled={saving}
            loading={testing}
            onClick={() => void testConnection()}
          >
            测试连接
          </Button>
          {editing && !isSystem ? (
            <Button danger disabled={saving || testing} onClick={remove}>删除供应商</Button>
          ) : null}
          <span className="provider-modal-footer-spacer" />
          <Button className="action-secondary" disabled={saving || testing} onClick={onClose}>取消</Button>
          <Button type="primary" loading={saving} disabled={testing} onClick={() => void save()}>
            确定
          </Button>
        </div>
      }
    >
      <div className="provider-edit-form">
        <div className="provider-edit-grid">
          <label className="provider-edit-field">
            <span>Provider ID</span>
            <Input
              placeholder="如 siliconflow-cn"
              value={form.providerKey}
              disabled={editing || saving || testing}
              onChange={(event) => setForm((current) => ({ ...current, providerKey: event.target.value }))}
            />
          </label>
          <label className="provider-edit-field">
            <span>展示名称</span>
            <Input
              value={form.displayName}
              disabled={saving || testing}
              onChange={(event) => setForm((current) => ({ ...current, displayName: event.target.value }))}
            />
          </label>
          <label className="provider-edit-field">
            <span>Provider Type</span>
            <Select
              aria-label="Provider Type"
              value={form.providerType}
              disabled={saving || testing}
              options={PROVIDER_TYPE_OPTIONS.map((option) => ({
                ...option,
                disabled: option.value === "anthropic" && noAnthropicPreset,
              }))}
              onChange={(value: string) => setForm((current) => ({
                ...current,
                providerType: value,
                baseUrl: isSystem && (value === "openai_compatible" || value === "anthropic")
                  ? PROVIDER_PROTOCOL_URLS[current.providerKey]?.[value] ?? current.baseUrl
                  : current.baseUrl,
              }))}
            />
          </label>
          <div className="provider-edit-field">
            <label htmlFor="provider-base-url">
              <span>Base URL</span>
            <Input
              id="provider-base-url"
              placeholder="https://api.example.com/v1"
              value={form.baseUrl}
              disabled={saving || testing}
              onChange={(event) => setForm((current) => ({ ...current, baseUrl: event.target.value }))}
            />
            </label>
          </div>
          <label className="provider-edit-field">
            <span>API Key Env</span>
            <Input value={form.apiKeyEnv} placeholder="如 DASHSCOPE_API_KEY" disabled={saving || testing}
              onChange={(event) => setForm((current) => ({ ...current, apiKeyEnv: event.target.value }))} />
          </label>
          <label className="provider-edit-field">
            <span>API Key</span>
            <Input.Password
              autoComplete="new-password"
              name="provider-api-key"
              placeholder={editing ? "输入供应商API_Key(只保存不回显)" : "可留空稍后补"}
              value={form.apiKey}
              disabled={saving || testing}
              onChange={(event) => setForm((current) => ({ ...current, apiKey: event.target.value }))}
            />
          </label>
          <div className="provider-edit-field">
            <span className="provider-field-heading">
              <label htmlFor="provider-models-endpoint">Models Endpoint</label>
              <Tooltip title="仅用于获取模型列表；切换协议后请检查此地址。" trigger={["hover", "focus"]}>
                <button type="button" className="provider-field-help" aria-label="Models Endpoint 说明"><QuestionCircleOutlined /></button>
              </Tooltip>
            </span>
            <Input
              id="provider-models-endpoint"
              placeholder="https://api.example.com/v1/models"
              value={form.modelsEndpoint}
              disabled={saving || testing}
              onChange={(event) => setForm((current) => ({ ...current, modelsEndpoint: event.target.value }))}
            />
          </div>
        </div>
        {form.providerType === "anthropic" ? (
          <p className="resource-hint">Anthropic Base URL 使用服务根地址或网关前缀，客户端会追加 /v1/messages；模型列表端点留空时使用 /v1/models。切换协议后请检查模型列表端点是否适用。</p>
        ) : null}
        <div className="provider-edit-status">
          <span id="provider-edit-status-label">状态</span>
          <Switch
            aria-labelledby="provider-edit-status-label"
            checkedChildren="启用"
            unCheckedChildren="停用"
            checked={form.enabled}
            disabled={saving || testing}
            onChange={(checked) => setForm((current) => ({ ...current, enabled: checked }))}
          />
        </div>
        <p className="resource-hint provider-status-hint">停用并保存会清除共享 Key 和 API Key Env；个人 Key 保留。重新启用需重新配置共享凭据。</p>
        <details className="provider-edit-advanced">
          <summary>高级配置</summary>
          <label className="provider-edit-field">
            <span>请求头 JSON</span>
            <Input.TextArea rows={4} value={form.requestHeaders} disabled={saving || testing}
              placeholder={provider?.has_request_headers ? "已配置（不回显）；留空保留，{} 清空" : "{}"}
              onChange={(event) => setForm((current) => ({ ...current, requestHeaders: event.target.value }))} />
          </label>
          {form.providerType === "anthropic" ? null : (
          <>
          <label className="provider-edit-field">
            <span>思考输出格式</span>
            <Select
              aria-label="思考输出格式"
              disabled={saving || testing}
              value={(() => {
                try { return JSON.parse(form.extraConfig)._melonclaw?.reasoning_format ?? "openai"; }
                catch { return "openai"; }
              })()}
              options={[
                { value: "openai", label: "标准 OpenAI（默认）" },
                { value: "reasoning_content", label: "独立思考字段（DeepSeek）" },
                { value: "think_tags", label: "正文 think 标签（MiniMax）" },
                { value: "reasoning_details", label: "思考详情字段（OpenRouter）" },
              ]}
              onChange={(value: string) => {
                try {
                  const config = parseJsonObject(form.extraConfig, "扩展配置");
                  config._melonclaw = { reasoning_format: value };
                  setForm((current) => ({ ...current, extraConfig: JSON.stringify(config, null, 2) }));
                } catch (error) {
                  notify.error(error instanceof Error ? error.message : String(error));
                }
              }}
            />
          </label>
          <label className="provider-edit-field">
            <span>扩展配置 JSON</span>
            <Input.TextArea rows={4} value={form.extraConfig} disabled={saving || testing}
              aria-describedby="provider-extra-config-help"
              onChange={(event) => setForm((current) => ({ ...current, extraConfig: event.target.value }))} />
          </label>
          <p className="resource-hint provider-edit-help" id="provider-extra-config-help">
            上方选择会同步到 <code>_melonclaw.reasoning_format</code>。
            <code>_melonclaw</code> 仅用于本地解析，其余扩展配置作为附加请求体发送，请勿填写密钥。
          </p>
          </>
          )}
          <p className="resource-hint">请求头留空保留，输入 {"{}"} 清空。</p>
        </details>
        <p className="resource-hint provider-scope-hint">
          {isAdmin ? "供应商配置全局共享" : "供应商由管理员统一管理"}
        </p>
      </div>
    </Modal>
  );
}

/* ---------- 供应商内模型管理弹窗 ---------- */

function ModelManageModal({
  purpose,
  providerKey,
  providers,
  models,
  userId,
  isAdmin,
  notify,
  onClose,
  onChanged,
}: {
  purpose: ModelPurpose;
  providerKey: string | null;
  providers: ManageableProvider[];
  models: ManageableModel[];
  userId: string;
  isAdmin: boolean;
  notify: Notify;
  onClose: () => void;
  onChanged: () => void;
}) {
  const provider = providers.find((item) => item.provider_key === providerKey) ?? null;
  const canWrite = provider !== null && (isAdmin || (purpose === "chat" && provider.has_my_key));
  const modelScope = isAdmin ? "global" : "user";
  const hasRemoteEndpoint = Boolean(provider?.models_endpoint || provider?.provider_type === "anthropic");
  const enabledModels = models.filter(
    (item) => item.provider_key === providerKey && item.enabled,
  );
  const allModels = models.filter((item) => item.provider_key === providerKey);
  const [remote, setRemote] = useState<{ id: string; display_name: string }[]>([]);
  const [remoteError, setRemoteError] = useState<string>();
  const [remoteRevision, setRemoteRevision] = useState(0);
  const [remoteLoading, setRemoteLoading] = useState(false);
  const [probeLoading, setProbeLoading] = useState(false);
  const [probeResult, setProbeResult] = useState<{ ok: boolean; text: string }>();
  const probeSequence = useRef(0);
  const [remoteSearch, setRemoteSearch] = useState("");
  const [addMode, setAddMode] = useState<"remote" | "manual">(hasRemoteEndpoint ? "remote" : "manual");
  const [manual, setManual] = useState({ displayName: "", modelName: "", supportsImageInput: true, contextWindow: DEFAULT_CONTEXT_WINDOW as number | null });
  const { modal } = AntdApp.useApp();
  const [editingModel, setEditingModel] = useState<ManageableModel | null>(null);
  const [editName, setEditName] = useState("");
  const [editModelName, setEditModelName] = useState("");
  const [editingChatModelKey, setEditingChatModelKey] = useState<string | null>(null);
  const [remoteWithoutImageInput, setRemoteWithoutImageInput] = useState<Set<string>>(() => new Set());
  const [busyKey, setBusyKey] = useState("");

  useEffect(() => {
    setEditingModel(null);
    setEditingChatModelKey(null);
    setRemoteWithoutImageInput(new Set());
    setRemote([]);
    setRemoteError(undefined);
    setRemoteSearch("");
    setAddMode(hasRemoteEndpoint ? "remote" : "manual");
    probeSequence.current += 1;
    setProbeLoading(false);
    setProbeResult(undefined);
    setManual({ displayName: "", modelName: "", supportsImageInput: true, contextWindow: DEFAULT_CONTEXT_WINDOW as number | null });
  }, [providerKey, hasRemoteEndpoint]);

  useEffect(() => {
    if (!providerKey || !canWrite || !hasRemoteEndpoint || addMode !== "remote") return;
    const controller = new AbortController();
    setRemoteLoading(true);
    setRemoteError(undefined);
    void (async () => {
      try {
        const result = await fetchRemoteModels(providerKey, { userId, purpose, signal: controller.signal });
        if (!controller.signal.aborted) setRemote(result.items);
      } catch (error: unknown) {
        if (!controller.signal.aborted) {
          setRemoteError(error instanceof Error ? error.message : "获取远端模型失败，请刷新重试。");
        }
      } finally {
        if (!controller.signal.aborted) setRemoteLoading(false);
      }
    })();
    return () => controller.abort();
  }, [providerKey, canWrite, hasRemoteEndpoint, addMode, userId, purpose, remoteRevision]);

  if (providerKey === null) return null;

  const runAction = async (action: () => Promise<unknown>, successText: string) => {
    try {
      await action();
      if (successText) notify.success(successText);
      onChanged();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : String(error));
    }
  };

  const addRemote = async (item: { id: string; display_name: string }) => {
    if (!provider) return;
    const key = `${provider.provider_key}:${item.id}`;
    setBusyKey(key);
    try {
      await createModel({
        userId,
        providerKey: provider.provider_key,
        scope: modelScope,
        displayName: item.display_name || item.id,
        modelName: item.id,
        purpose,
        contextWindow: purpose !== "document_parser" ? DEFAULT_CONTEXT_WINDOW : null,
        supportsImageInput: purpose === "chat" ? !remoteWithoutImageInput.has(item.id) : undefined,
      });
      notify.success(`已添加 ${item.id}`);
      onChanged();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : String(error));
    } finally {
      setBusyKey("");
    }
  };

  const testManualModel = async () => {
    if (!provider || !manual.modelName.trim() || probeLoading) return;
    const sequence = ++probeSequence.current;
    setProbeLoading(true);
    setProbeResult(undefined);
    try {
      await apiRequest<{ ok: boolean }>("/api/models/probe", {
        method: "POST", body: { provider_key: provider.provider_key, scope: modelScope, model_name: manual.modelName.trim() },
      });
      if (sequence === probeSequence.current) setProbeResult({ ok: true, text: "连接成功，模型已返回文本。" });
    } catch (error) {
      if (sequence === probeSequence.current) setProbeResult({ ok: false, text: error instanceof Error ? error.message : "连接失败，请检查供应商配置。" });
    } finally {
      if (sequence === probeSequence.current) setProbeLoading(false);
    }
  };

  const submitManual = () => {
    const contextWindow = manual.contextWindow;
    if (!provider || (purpose !== "document_parser" && (!contextWindow || contextWindow <= 0))) return;
    void runAction(async () => {
      await createModel({
        userId,
        providerKey: provider.provider_key,
        scope: modelScope,
        displayName: manual.displayName.trim(),
        modelName: manual.modelName.trim(),
        purpose,
        contextWindow: purpose !== "document_parser" ? contextWindow! : null,
        supportsImageInput: purpose === "chat" ? manual.supportsImageInput : undefined,
      });
      probeSequence.current += 1;
      setProbeLoading(false);
      setProbeResult(undefined);
      setManual({ displayName: "", modelName: "", supportsImageInput: true, contextWindow: DEFAULT_CONTEXT_WINDOW as number | null });
    }, "已创建模型");
  };

  const activeAddMode: "remote" | "manual" = !hasRemoteEndpoint && addMode === "remote" ? "manual" : addMode;
  const createManualButton = (
    <Button className="manual-model-create" type="primary" onClick={submitManual} disabled={!manual.displayName.trim() || !manual.modelName.trim() || (purpose === "chat" && (!manual.contextWindow || manual.contextWindow <= 0))}>
      创建
    </Button>
  );
  const remoteAddedIds = new Set(allModels.filter((item) => item.scope === modelScope).map((item) => item.model_name));
  const remoteFiltered = remote.filter((item) =>
    item.id.toLowerCase().includes(remoteSearch.trim().toLowerCase()),
  );

  return (
    <>
    <Modal
      open={providerKey !== null}
      className="model-manage-modal"
      title={provider ? `管理模型 · ${provider.display_name}` : "管理模型"}
      footer={null}
      onCancel={onClose}
      width={800}
    >
      <h3 className="skill-group-title">
        {allModels.length === enabledModels.length
          ? `已配置模型（${allModels.length}）`
          : `已配置模型（${allModels.length}，已启用 ${enabledModels.length}）`}
      </h3>
      <ul className="resource-list">
        {allModels.map((model) => {
          const canEdit = model.scope === "global" ? isAdmin : model.created_by === userId;
          const editing = editingChatModelKey === model.model_key;
          const supportsImageInput = model.input_modalities.includes("image");
          const setDefault = () => void runAction(
            () => updateModel(model.model_key, { userId, isDefault: true }),
            "已设为默认模型",
          );
          const confirmDelete = () => modal.confirm({
            ...deleteConfirmation({ title: "删除模型？", name: model.display_name, metadata: model.model_name, icon: <Icon name="brain" size={20} />, description: "已绑定知识库的模型不能删除。" }),
            onOk: async () => { await deleteModel(model.model_key, { userId }); onChanged(); },
          });
          const toggle = (
            <Switch size="small" checked={model.enabled} aria-label={`启用 ${model.display_name}`}
              onChange={(checked) => void runAction(
                () => updateModel(model.model_key, { userId, enabled: checked }),
                checked ? "已启用" : "已停用",
              )}
            />
          );
          return (
            <li key={model.model_key} className={purpose === "chat" ? "resource-item chat-model-row" : "resource-item"}>
              <span className="resource-copy">
                <span className="resource-title">
                  {model.display_name}
                  {model.is_default ? <span className="resource-badge model-default-badge">默认</span> : null}
                  {!model.enabled ? <span className="resource-warning">（已停用）</span> : null}
                </span>
                <span className="resource-description">
                  {model.model_name}
                  {purpose === "document_parser" ? " · 文档解析" : null}
                </span>
                {purpose === "chat" ? (
                  <span className="model-capabilities">
                    <span className={supportsImageInput ? "resource-badge model-image-badge" : "resource-badge"}>
                      {supportsImageInput ? "支持图片输入" : "不支持图片输入"}
                    </span>
                    <span className="resource-badge">
                      上下文 {model.context_window == null ? "未设置" : `${model.context_window.toLocaleString()} tokens`}
                    </span>
                  </span>
                ) : null}
              </span>
              {canEdit && (purpose === "chat" ? (
                <div className="chat-model-actions">
                  <Button size="small" aria-expanded={editing} onClick={() => setEditingChatModelKey(editing ? null : model.model_key)}>
                    编辑
                  </Button>
                  {toggle}
                  <Dropdown trigger={["click"]} menu={{ items: [
                    { key: "default", label: "设为默认", disabled: model.is_default || !model.enabled, onClick: setDefault },
                    { key: "delete", label: "删除模型", danger: true, onClick: confirmDelete },
                  ] }}>
                    <Button size="small" aria-label={`${model.display_name}的更多操作`} aria-haspopup="menu" title="更多操作">…</Button>
                  </Dropdown>
                </div>
              ) : (
                <>
                  <Button size="small" onClick={() => { setEditingModel(model); setEditName(model.display_name); setEditModelName(model.model_name); }}>编辑</Button>
                  <Button size="small" loading={busyKey === model.model_key} onClick={() => {
                    setBusyKey(model.model_key);
                    void runAction(() => apiRequest<{ summary: string }>(`/api/models/${encodeURIComponent(model.model_key)}/test-connection`, { method: "POST" }).then((r) => notify.success(r.summary)), "").finally(() => setBusyKey(""));
                  }}>连接测试</Button>
                  {toggle}
                  {!model.is_default && model.enabled ? <Button type="primary" size="small" onClick={setDefault}>设为默认</Button> : null}
                  <Button size="small" danger onClick={confirmDelete}>删除</Button>
                </>
              ))}
              {canEdit && purpose === "chat" && editing ? (
                <ChatModelSettingsEditor
                  model={model}
                  userId={userId}
                  onCancel={() => setEditingChatModelKey(null)}
                  onSaved={() => {
                    setEditingChatModelKey((current) => current === model.model_key ? null : current);
                    onChanged();
                  }}
                />
              ) : null}
            </li>
          );
        })}
        {allModels.length === 0 ? (
          <li className="resource-empty">该供应商下还没有模型，可在下方从远端获取或手动添加。</li>
        ) : null}
      </ul>

      {canWrite ? (
        <section className="model-add-section" aria-label="添加模型">
          <div className="model-add-header">
            <div className="model-add-heading">
              <h3 className="skill-group-title">添加模型</h3>
              {!hasRemoteEndpoint ? (
                <span className="resource-hint">该供应商未配置模型列表端点</span>
              ) : null}
            </div>
            <Segmented
              aria-label="添加模型方式"
              value={activeAddMode}
              onChange={(value) => setAddMode(value as "remote" | "manual")}
              options={[
                { label: "从远端获取", value: "remote", disabled: !hasRemoteEndpoint },
                { label: "手动添加", value: "manual" },
              ]}
            />
          </div>

          {activeAddMode === "remote" ? (
            <div className="model-add-panel">
                  <div className="resource-actions model-remote-toolbar">
                    <Input
                      allowClear
                      placeholder="搜索远端模型..."
                      prefix={<Icon name="search" size={14} />}
                      value={remoteSearch}
                      onChange={(event) => setRemoteSearch(event.target.value)}
                      className="skill-search"
                    />
                    <span className="resource-hint">远端候选（{remoteFiltered.length}）</span>
                    <Button
                      icon={<Icon name="refresh-cw" size={14} />}
                      loading={remoteLoading}
                      aria-label="刷新远端模型"
                      title="刷新远端模型"
                      onClick={() => setRemoteRevision((current) => current + 1)}
                    />
                  </div>
                  {remoteError ? <p className="resource-empty model-remote-empty" role="alert">{remoteError}</p> : null}
                  {remoteLoading && remote.length === 0 ? <p className="resource-empty model-remote-empty" role="status">正在获取远端模型…</p> : null}
                  {remoteFiltered.length > 0 ? (
                    <ul className="resource-list model-remote-list">
                      {remoteFiltered.slice(0, 100).map((item) => {
                        const added = remoteAddedIds.has(item.id);
                        const busy = busyKey === `${provider?.provider_key}:${item.id}`;
                        return (
                          <li key={item.id} className="resource-item">
                            <span className="resource-copy">
                              <span className="resource-title">{item.display_name}</span>
                              <span className="resource-description">{item.id}</span>
                            </span>
                            {added ? (
                              <span className="resource-hint">已添加</span>
                            ) : (
                              <>
                                {purpose === "chat" ? (
                                  <Checkbox checked={!remoteWithoutImageInput.has(item.id)} disabled={busy} onChange={(event) => {
                                    const checked = event.target.checked;
                                    setRemoteWithoutImageInput((current) => {
                                      const next = new Set(current);
                                      if (checked) next.delete(item.id);
                                      else next.add(item.id);
                                      return next;
                                    });
                                  }}>支持图片输入</Checkbox>
                                ) : null}
                                <Button type="primary" size="small" loading={busy} onClick={() => void addRemote(item)}>
                                  添加
                                </Button>
                              </>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  ) : !remoteLoading && !remoteError ? (
                    <p className="resource-empty model-remote-empty">
                      {remote.length === 0 ? "未获取到远端模型，可刷新重试或切换到手动添加。" : "没有匹配的远端模型。"}
                    </p>
                  ) : null}
            </div>
          ) : (
            <div className="resource-form model-add-panel">
              <div className="manual-model-fields">
                <label className="provider-field">
                  模型名称
                  <Input
                    placeholder="用于显示的名称，如 DeepSeek-V4.1-Flash"
                    value={manual.displayName}
                    onChange={(event) => setManual((c) => ({ ...c, displayName: event.target.value }))}
                  />
                </label>
                <label className="provider-field">
                  模型 ID
                  <Input
                    placeholder="供应商 API 请求中 model 的值，如 deepseek-flash"
                    value={manual.modelName}
                    onChange={(event) => { probeSequence.current += 1; setProbeLoading(false); setProbeResult(undefined); setManual((c) => ({ ...c, modelName: event.target.value })); }}
                  />
                </label>
                {purpose === "chat" ? (
                  <>
                    <ContextWindowInput value={manual.contextWindow} onChange={(value) => {
                      setManual((current) => ({ ...current, contextWindow: value }));
                    }} />
                    <div className="manual-model-checkbox">
                      <Checkbox checked={manual.supportsImageInput} onChange={(event) => {
                        const supportsImageInput = event.target.checked;
                        setManual((current) => ({ ...current, supportsImageInput }));
                      }}>支持图片输入</Checkbox>
                    </div>
                  </>
                ) : null}
              </div>
              <div className="manual-model-footer">
                {purpose === "chat" ? (
                  <p className="resource-hint manual-model-hint" role="status">
                    {probeResult ? <span className={probeResult.ok ? "model-probe-success" : "model-probe-error"}>{probeResult.text} </span> : null}
                    将发送一次简短文本请求，可能产生少量费用。
                  </p>
                ) : (
                  <p className="resource-hint manual-model-hint">使用 OpenAI 兼容图片识别接口；不设置聊天上下文窗口</p>
                )}
                <span className="manual-model-buttons">
                  {purpose === "chat" ? (
                    <Button onClick={() => void testManualModel()} disabled={!manual.modelName.trim()} loading={probeLoading}>测试链接</Button>
                  ) : null}
                  {createManualButton}
                </span>
              </div>
            </div>
          )}
        </section>
      ) : (
        <p className="resource-hint" style={{ marginTop: 12 }}>
          请先配置自己的 API Key，再添加个人模型。管理员共享的模型可直接使用。
        </p>
      )}
    </Modal>
    <Modal
      title="编辑知识库模型"
      open={editingModel !== null}
      onCancel={() => setEditingModel(null)}
      onOk={() => void runAction(async () => {
        if (!editingModel) return;
        await updateModel(editingModel.model_key, { userId, displayName: editName, modelName: editModelName });
        setEditingModel(null);
      }, "已更新模型")}
    >
      <label>显示名称<Input value={editName} onChange={(e) => setEditName(e.target.value)} /></label>
      <label>模型名称<Input value={editModelName} onChange={(e) => setEditModelName(e.target.value)} /></label>
      <p className="resource-hint">已绑定的模型语义不能修改。供应商 Key 在既有供应商编辑中维护。</p>
    </Modal>
    </>
  );
}

/* ---------- 我的 Key 弹窗（所有用户） ---------- */

function MyKeyModal({
  provider,
  userId,
  notify,
  onClose,
  onChanged,
}: {
  provider: ManageableProvider;
  userId: string;
  notify: Notify;
  onClose: () => void;
  onChanged: () => void;
}) {
  const [apiKey, setApiKey] = useState("");
  const [saving, setSaving] = useState(false);

  const save = async () => {
    setSaving(true);
    try {
      await setMyProviderKey(provider.provider_key, { userId, apiKey: apiKey.trim() });
      notify.success("已保存我的 Key");
      onClose();
      onChanged();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : String(error));
    } finally {
      setSaving(false);
    }
  };

  const clear = async () => {
    try {
      await deleteMyProviderKey(provider.provider_key, { userId });
      notify.success("已清除我的 Key，个人模型将不可用");
      onClose();
      onChanged();
    } catch (error) {
      notify.error(error instanceof Error ? error.message : String(error));
    }
  };

  return (
    <Modal
      open={provider !== null}
      className="provider-key-modal"
      title={`我的 Key · ${provider?.display_name}`}
      okText="保存"
      cancelText="取消"
      confirmLoading={saving}
      onCancel={onClose}
      onOk={() => void save()}
      width={520}
    >
      <div className="resource-form">
        <p className="resource-hint provider-key-url">{provider.base_url}</p>
        <Input.Password
          autoComplete="new-password"
          name={`provider-api-key-${provider.provider_key}`}
          placeholder="输入供应商API_Key(只保存不回显)"
          value={apiKey}
          onChange={(event) => setApiKey(event.target.value)}
        />
        {provider?.has_my_key ? (
          <Button className="provider-key-clear" danger onClick={() => void clear()}>
            清除我的 Key
          </Button>
        ) : null}
      </div>
    </Modal>
  );
}
