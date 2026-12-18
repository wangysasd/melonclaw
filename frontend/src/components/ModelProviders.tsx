import { useEffect, useMemo, useState } from "react";
import { App as AntdApp, Button, Input } from "antd";

import { listManageableModels, listManageableProviders } from "../api/client";
import { sharedRead } from "../api/sharedRead";
import type { ManageableModel, ManageableProvider } from "../types/api";
import { Icon } from "./Icon";
import { getProviderAvatar } from "./providerIcons";

import { Notify } from "./providerFields";
import { ProviderModal } from "./ProviderModal";
import { ModelManageModal } from "./ModelManageModal";
import { MyKeyModal } from "./MyKeyModal";

interface ModelSectionProps {
  canManageGlobalModels: boolean;
  userId: string;
  isAdmin: boolean;
  notify: Notify;
  onChanged?: () => void;
}

export function ModelSection({ userId, isAdmin, canManageGlobalModels, notify, onChanged }: ModelSectionProps) {
  const { modal } = AntdApp.useApp();
  const [providers, setProviders] = useState<ManageableProvider[]>([]);
  const [models, setModels] = useState<ManageableModel[]>([]);
  const [loading, setLoading] = useState(false);
  const [search, setSearch] = useState("");
  const [editingKey, setEditingKey] = useState<string | "new" | null>(null);
  const [managingKey, setManagingKey] = useState<string | null>(null);
  const [myKeyProvider, setMyKeyProvider] = useState<ManageableProvider | null>(null);

  const [revision, setRevision] = useState(0);
  const reload = () => setRevision(value => value + 1);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    // 等同步的挂载与清理结束，避免 StrictMode 首次试挂载发出请求。
    queueMicrotask(async () => {
      if (signal.aborted) return;
      setLoading(true);
      try {
        const [providerData, modelData] = await Promise.all([
          sharedRead(["model-providers", userId, revision], signal, s => listManageableProviders({ userId }, s)),
          sharedRead(["models/manage", userId, revision], signal, s => listManageableModels({ userId }, s)),
        ]);
        if (signal.aborted) return;
        setProviders(providerData.items);
        setModels(modelData.items);
      } catch (error) {
        if (!signal.aborted) notify.error(error instanceof Error ? error.message : String(error));
      } finally {
        if (!signal.aborted) setLoading(false);
      }
    });
    return () => controller.abort();
  }, [userId, notify, revision]);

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

  const refreshAll = () => {
    reload();
    onChanged?.();
  };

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
            onClick={reload}
          />
        </div>
      </div>
      <p className="resource-hint">
        {isAdmin
          ? "你建的供应商全局共享，默认给全员用"
          : "管理员共享的模型可直接使用；已启用仅表示你已配置自己的 API Key"}。支持 OpenAI 兼容协议和 Anthropic Messages 协议。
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
        onChanged={refreshAll}
      /> : null}
      <ModelManageModal
        key={managingKey ?? "closed"}
        providerKey={managingKey}
        providers={providers}
        models={models}
        userId={userId}
        isAdmin={canManageGlobalModels}
        notify={notify}
        onClose={() => setManagingKey(null)}
        onChanged={refreshAll}
      />
      {myKeyProvider ? (
        <MyKeyModal
          key={`${userId}:${myKeyProvider.provider_key}`}
          provider={myKeyProvider}
          userId={userId}
          notify={notify}
          onClose={() => setMyKeyProvider(null)}
          onChanged={refreshAll}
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
