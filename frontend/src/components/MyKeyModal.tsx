import { modalDismissal } from "./modalDismissal";
import { useState } from "react";
import { Button, Input, Modal } from "antd";

import { deleteMyProviderKey, setMyProviderKey } from "../api/client";
import type { ManageableProvider } from "../types/api";

import { Notify } from "./providerFields";

export function MyKeyModal({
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
      {...modalDismissal(saving)}
      onCancel={() => { if (!saving) onClose(); }}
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
