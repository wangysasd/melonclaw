import { useWorkspaceControls } from "../state/workspaceControls";
import { App, Dropdown, Tooltip } from "antd";

import { confirmModal } from "./deleteConfirmation";
import { Icon } from "./Icon";
import { useSession } from "../state/session";

export function UserPicker() {
  const controls = useWorkspaceControls();
  const session = useSession("identity");
  const enabled = session.account.permissions.switch_user;
  const { modal } = App.useApp();
  const items = session.users.map((user) => ({
    key: user.user_id,
    label: user.user_name_zh || user.username || user.display_name || user.user_id,
  }));

  if (!enabled) return null;

  return (
    <div className="user-picker">
      <Tooltip title="更换用户" placement="right" trigger={["hover", "focus"]}>
        <Dropdown
          classNames={{ root: "user-switch-menu" }}
          trigger={["click"]}
          placement="rightBottom"
          menu={{
            items,
            selectable: true,
            selectedKeys: session.userId ? [session.userId] : [],
            onClick: ({ key }) => {
              if (key === session.userId) return;
              const clean = !controls.dirty;
              if (clean) void session.changeUser(String(key));
              else modal.confirm({ ...confirmModal({ title: "切换用户", content: "未发送内容将被清除，是否继续？", okText: "切换" }), onOk: () => session.changeUser(String(key)) });
            },
          }}
          disabled={session.users.length === 0}
        >
          <button
            type="button"
            className="global-nav-button"
            aria-label="更换用户"
          >
            <Icon name="user-switch" size={20} />
          </button>
        </Dropdown>
      </Tooltip>
    </div>
  );
}
