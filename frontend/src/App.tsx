import { TermsPage } from "./components/TermsPage";
import { WorkspaceControls } from "./state/workspaceControls";
import { AuthGate } from "./components/AuthGate";
import { PrivacyPage } from "./components/PrivacyPage";
import { lazyView } from "./components/lazyView";
import { App as AntdApp, ConfigProvider } from "antd";
import XProvider from "@ant-design/x/es/x-provider";
import zhCN from "antd/locale/zh_CN";
import { useEffect, useState } from "react";

import { SessionProvider } from "./state/session";
import { tokenCss } from "./theme/tokens";
import { antdTheme, overlayStyles } from "./theme/antd";
const Workspace = lazyView("工作区", () => import("./Workspace"));

function isPrivacyLocation() {
  const path = window.location.pathname.replace(/\/+$/, "") || "/";
  return path === "/privacy" || path === "/terms";
}

export default function App() {
  const [privacy, setPrivacy] = useState(isPrivacyLocation);
  useEffect(() => {
    const sync = () => setPrivacy(isPrivacyLocation());
    window.addEventListener("popstate", sync);
    return () => window.removeEventListener("popstate", sync);
  }, []);
  return (
    <ConfigProvider theme={antdTheme} locale={zhCN}
      modal={{ styles: { ...overlayStyles, container: { padding: 0 } } }}
      drawer={{ styles: overlayStyles }}>
      <style>{tokenCss}</style>
      <XProvider theme={antdTheme}>
        <AntdApp>
          {privacy ? (window.location.pathname.replace(/\/+$/, "") === "/terms" ? <TermsPage /> : <PrivacyPage />) : <AuthGate>{(user, smsLogin) => <SessionProvider key={user.user_id} initialUser={user} smsLogin={smsLogin}><WorkspaceControls><Workspace /></WorkspaceControls></SessionProvider>}</AuthGate>}
        </AntdApp>
      </XProvider>
    </ConfigProvider>
  );
}
