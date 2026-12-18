import { useEffect, useRef, useState } from "react";
import { App as AntdApp, Button, Checkbox, Dropdown, Input, Modal, Segmented, Switch } from "antd";

import { apiRequest, createModel, deleteModel, fetchRemoteModels, updateModel } from "../api/client";
import type { ManageableModel, ManageableProvider } from "../types/api";
import { ChatModelSettingsEditor, ContextWindowInput, DEFAULT_CONTEXT_WINDOW } from "./ModelContextWindow";
import { Icon } from "./Icon";
import { deleteConfirmation } from "./deleteConfirmation";

import { Notify } from "./providerFields";

export function ModelManageModal({
  providerKey,
  providers,
  models,
  userId,
  isAdmin,
  notify,
  onClose,
  onChanged,
}: {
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
  const canWrite = provider !== null && (isAdmin || (provider.has_my_key));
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
  const [editingChatModelKey, setEditingChatModelKey] = useState<string | null>(null);
  const [remoteWithoutImageInput, setRemoteWithoutImageInput] = useState<Set<string>>(() => new Set());
  const [busyKey, setBusyKey] = useState("");

  useEffect(() => {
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
        const result = await fetchRemoteModels(providerKey, { userId, purpose: "chat", signal: controller.signal });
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
  }, [providerKey, canWrite, hasRemoteEndpoint, addMode, userId, remoteRevision]);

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
        contextWindow: DEFAULT_CONTEXT_WINDOW,
        supportsImageInput: !remoteWithoutImageInput.has(item.id),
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
    if (!provider || ((!contextWindow || contextWindow <= 0))) return;
    void runAction(async () => {
      await createModel({
        userId,
        providerKey: provider.provider_key,
        scope: modelScope,
        displayName: manual.displayName.trim(),
        modelName: manual.modelName.trim(),
        contextWindow,
        supportsImageInput: manual.supportsImageInput,
      });
      probeSequence.current += 1;
      setProbeLoading(false);
      setProbeResult(undefined);
      setManual({ displayName: "", modelName: "", supportsImageInput: true, contextWindow: DEFAULT_CONTEXT_WINDOW as number | null });
    }, "已创建模型");
  };

  const activeAddMode: "remote" | "manual" = !hasRemoteEndpoint && addMode === "remote" ? "manual" : addMode;
  const createManualButton = (
    <Button className="manual-model-create" type="primary" onClick={submitManual} disabled={!manual.displayName.trim() || !manual.modelName.trim() || (!manual.contextWindow || manual.contextWindow <= 0)}>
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
            ...deleteConfirmation({ title: "删除模型？", name: model.display_name, metadata: model.model_name, icon: <Icon name="brain" size={20} />, description: "已选择此模型的任务和待恢复对话将无法使用它。" }),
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
            <li key={model.model_key} className="resource-item chat-model-row">
              <span className="resource-copy">
                <span className="resource-title">
                  {model.display_name}
                  {model.is_default ? <span className="resource-badge model-default-badge">默认</span> : null}
                  {!model.enabled ? <span className="resource-warning">（已停用）</span> : null}
                </span>
                <span className="resource-description">
                  {model.model_name}
                </span>
                <span className="model-capabilities">
                  <span className={supportsImageInput ? "resource-badge model-image-badge" : "resource-badge"}>
                    {supportsImageInput ? "支持图片输入" : "不支持图片输入"}
                  </span>
                  <span className="resource-badge">
                    上下文 {model.context_window == null ? "未设置" : `${model.context_window.toLocaleString()} tokens`}
                  </span>
                </span>
              </span>
              {canEdit && (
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
              )}
              {canEdit && editing ? (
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
                                <Checkbox checked={!remoteWithoutImageInput.has(item.id)} disabled={busy} onChange={(event) => {
                                  const checked = event.target.checked;
                                  setRemoteWithoutImageInput((current) => {
                                    const next = new Set(current);
                                    if (checked) next.delete(item.id);
                                    else next.add(item.id);
                                    return next;
                                  });
                                }}>支持图片输入</Checkbox>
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
              </div>
              <div className="manual-model-footer">
                <p className="resource-hint manual-model-hint" role="status">
                  {probeResult ? <span className={probeResult.ok ? "model-probe-success" : "model-probe-error"}>{probeResult.text} </span> : null}
                  将发送一次简短文本请求，可能产生少量费用。
                </p>
                <span className="manual-model-buttons">
                  <Button onClick={() => void testManualModel()} disabled={!manual.modelName.trim()} loading={probeLoading}>测试链接</Button>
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
    </>
  );
}
