import { lazyView } from "./lazyView";
import { useState } from "react";
import { App as AntdApp, Button, Tabs } from "antd";

import type { SkillOption } from "../types/api";
import { useSession } from "../state/session";
import { Icon } from "./Icon";
import { SkillManager } from "./SkillManager";
import { WorkspaceHeader } from "./WorkspaceHeader";

const McpManager = lazyView("连接器", async () => ({ default: (await import("./McpManager")).McpManager }));

const ModelSection = lazyView("模型", async () => ({ default: (await import("./ModelProviders")).ModelSection }));

const EnvironmentManager = lazyView("环境变量", async () => ({ default: (await import("./EnvironmentManager")).EnvironmentManager }));

interface ResourceViewProps {
  onClose: () => void;
  onTrySkill?: (skill: SkillOption) => void;
  /** 打开时默认选中的 TAB（模型选择器「添加自定义模型」跳进来时传 models）。 */
  initialTab?: string;
  onTabChange?: (tab: string) => void;
}

/**
 * 技能与连接器管理区：占据侧栏之外的整个聊天区域，也可管理自定义模型。
 * 权限提示：后端对每个操作都做强校验，这里只做展示层隐藏。
 */
export function ResourceView({ onClose, onTrySkill, initialTab = "skills", onTabChange }: ResourceViewProps) {
  const session = useSession("identity");
  const { message } = AntdApp.useApp();
  const [activeTab, setActiveTab] = useState(initialTab);
  const userId = session.userId;
  const { permissions } = session.account;
  return (
    <main className="resource-view" data-active-tab={activeTab} aria-label="拓展">
      <WorkspaceHeader title="拓展" icon="blocks" actions={
        <Button className="action-secondary" icon={<Icon name="arrow-up" size={16} rotate={-90} />} onClick={onClose}>
          返回聊天
        </Button>
      } />
      <Tabs
        className="resource-view-tabs"
        tabBarGutter={0}
        activeKey={activeTab}
        onChange={(tab) => { setActiveTab(tab); onTabChange?.(tab); }}
        items={[
          {
            key: "skills",
            label: (
              <span className="resource-tab-label">
                <Icon name="book-open" size={18} /> 技能
              </span>
            ),
            children: (
              <SkillManager
                key={userId}
                userId={userId}
                isAdmin={permissions.manage_shared_skills}
                onChanged={() => void session.refreshSkills()}
                onTrySkill={onTrySkill}
                notify={message}
              />
            ),
          },
          {
            key: "mcp",
            label: (
              <span className="resource-tab-label">
                <Icon name="plug" size={18} /> 连接器
              </span>
            ),
            children: (
              <McpManager key={userId} userId={userId} isAdmin={permissions.manage_shared_mcp} notify={message} />
            ),
          },
          {
            key: "models",
            label: (
              <span className="resource-tab-label">
                <Icon name="brain" size={18} /> 模型
              </span>
            ),
            children: (
              <ModelSection
                key={userId}
                userId={userId}
                isAdmin={permissions.manage_providers}
                canManageGlobalModels={permissions.manage_global_models}
                onChanged={() => void session.refreshModels()}
                notify={message}
              />
            ),
          },
          {
            key: "environment",
            label: (
              <span className="resource-tab-label">
                <Icon name="terminal" size={18} /> 环境变量
              </span>
            ),
            children: <EnvironmentManager key={userId} userId={userId} isAdmin={permissions.manage_global_environment} />,
          },
        ]}
      />
    </main>
  );
}
