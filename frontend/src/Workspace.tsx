import { useVisibleRefresh } from "./hooks/useVisibleRefresh";
import { lazyView } from "./components/lazyView";
import { useCallback, useEffect, useState } from "react";

import { ChatView } from "./components/ChatView";
import { ProjectDialog } from "./components/ProjectDialog";
import { GlobalNav, type WorkspaceView } from "./components/GlobalNav";
import { readStorage, writeStorage } from "./state/storage";
import { Sidebar } from "./components/Sidebar";
import { useSession } from "./state/session";
import type { SkillOption } from "./types/api";
import "./styles/chat.css";
import "./styles/sidebar.css";
import "./styles/artifacts.css";

import "./styles/resources.css";
import "./styles/management.css";
import "./styles/chat-content.css";

const TaskCenter = lazyView("定时任务", () => import("./components/tasks/TaskCenter"));
const AccountManagement = lazyView("账户管理", async () => ({ default: (await import("./components/AccountManagement")).AccountManagement }));
const MyReports = lazyView("反馈", async () => ({ default: (await import("./components/MyReports")).MyReports }));
const KnowledgeManager = lazyView("知识库", async () => ({ default: (await import("./components/KnowledgeManager")).KnowledgeManager }));
const ResourceView = lazyView("拓展", async () => ({ default: (await import("./components/ResourceView")).ResourceView }));

const RESOURCE_TABS = new Set(["skills", "mcp", "models", "environment"]);

export default function Workspace() {
  const session = useSession("shell");
  const { startNewConversation, selectConversation, refreshConversations } = session;
  const [projectDialogOpen, setProjectDialogOpen] = useState(false);
  const [moveConversationId, setMoveConversationId] = useState<string | null>(null);
  const [view, setView] = useState<WorkspaceView>("chat");
  const openTasks = () => setView("tasks");
  const [resourceTab, setResourceTab] = useState(() => {
    const tab = readStorage("melonclaw.resource_tab.v1");
    return tab && RESOURCE_TABS.has(tab) ? tab : "skills";
  });
  const [initialSkill, setInitialSkill] = useState<SkillOption | null>(null);

  const openTaskConversation = useCallback((conversationId: string) => {
    startNewConversation();
    selectConversation(conversationId);
    void refreshConversations();
    setInitialSkill(null); setView("chat");
  }, [startNewConversation, selectConversation, refreshConversations]);
  useVisibleRefresh(session.refreshTaskConversations, 30000, session.contextReady && session.status?.status === "ready");
  const openProjectDialog = (conversationId?: string) => {
    setMoveConversationId(conversationId ?? null);
    setProjectDialogOpen(true);
  };

  const closeProjectDialog = () => {
    setProjectDialogOpen(false);
    setMoveConversationId(null);
  };

  const newConversation = () => {
    setInitialSkill(null);
    setView("chat");
    session.startNewConversation();
  };

  const clearInitialSkill = useCallback(() => setInitialSkill(null), []);

  // 全局快捷键：⌘K / Ctrl+K 新建对话。
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        newConversation();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session.startNewConversation]);

  return (
    <div className="app-shell">
      <GlobalNav onKnowledge={() => setView("knowledge")} onTasks={() => openTasks()} view={view} onHome={() => setView("chat")} onResources={() => setView("resources")} onAdmin={() => setView("admin")} onFeedback={() => setView("reports")} />
      <div className="home-workspace" hidden={view !== "chat"}>
        <Sidebar key={`sidebar:${session.userId}`} onNewConversation={newConversation} onOpenProjectDialog={openProjectDialog} onNavigateChat={() => setView("chat")} />
        <ChatView
          key={`chat:${session.userId}`}
          active={view === "chat"}
          onOpenProjectDialog={() => openProjectDialog()}
          onOpenModelSettings={() => {
            setResourceTab("models");
            writeStorage("melonclaw.resource_tab.v1", "models");
            setView("resources");
          }}
          initialSkill={initialSkill}
          onInitialSkillApplied={clearInitialSkill}
        />
      </div>
      {view === "knowledge" ? <KnowledgeManager key={session.userId} onClose={() => setView("chat")} /> : null}
      {view === "tasks" ? <TaskCenter key={session.userId} onClose={() => setView("chat")} onOpenConversation={openTaskConversation} /> : null}
      {view === "resources" ? (
        <ResourceView
          key={session.userId}
          initialTab={resourceTab}
          onTabChange={(tab) => { setResourceTab(tab); writeStorage("melonclaw.resource_tab.v1", tab); }}
          onClose={() => setView("chat")}
          onTrySkill={(skill) => {
            session.startNewConversation();
            setInitialSkill(skill);
            setView("chat");
          }}
        />
      ) : null}
      {view === "admin" && session.account.permissions.manage_system ? <AccountManagement onClose={() => setView("chat")} /> : null}
      {view === "reports" ? <MyReports key={session.userId} onClose={() => setView("chat")} /> : null}
      <ProjectDialog
        open={projectDialogOpen}
        moveConversationId={moveConversationId}
        onClose={closeProjectDialog}
      />
    </div>
  );
}
