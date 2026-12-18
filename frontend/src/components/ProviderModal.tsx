import { modalDismissal } from "./modalDismissal";
import { useEffect, useState } from "react";
import { App as AntdApp, Button, Input, Modal, Select, Switch, Tooltip } from "antd";
import { QuestionCircleOutlined } from "@ant-design/icons";

import { createProvider, deleteProvider, testProviderConnection, updateProvider } from "../api/client";
import type { ManageableProvider } from "../types/api";
import { Icon } from "./Icon";
import { deleteConfirmation } from "./deleteConfirmation";

import {
  Notify,
  PROVIDER_TYPE_OPTIONS,
  PROVIDER_PROTOCOL_URLS,
  NO_ANTHROPIC_PRESET,
  parseJsonObject,
  parseProviderHeaders,
} from "./providerFields";

export function ProviderModal({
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
      {...modalDismissal(saving || testing)}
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
