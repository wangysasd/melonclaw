import { sharedRead } from "../../api/sharedRead";
import { tablePagination } from "../tablePresentation";
import { Alert, App, Button, Dropdown, Input, Select, Space } from "antd";
import { ResponsiveManagementTable } from "../ResponsiveManagementTable";
import { useCallback, useRef, useState } from "react";
import { ApiError } from "../../api/client";
import { taskApi, type Task } from "../../api/tasks";
import { createRequestId } from "../../lib/requestId";
import { confirmModal, deleteConfirmation } from "../deleteConfirmation";
import { Icon } from "../Icon";
import { WorkspaceHeader } from "../WorkspaceHeader";
import { tokens } from "../../theme/tokens";
import { useSession } from "../../state/session";
import { StatusTag, statusNames, TaskTime } from "./presentation";
import { scheduleLabel, zonedLocal } from "./schedule";
import { TaskEditor } from "./TaskEditor";
import { TaskRunsDrawer } from "./TaskRunsDrawer";
import { useTaskPolling } from "./useTaskPolling";
import "../../styles/tasks.css";

export default function TaskCenter({ onClose, onOpenConversation }: { onClose: () => void; onOpenConversation?: (conversationId: string) => void }) {
  const session = useSession("directory");
  const { message, modal } = App.useApp();
  const systemAdmin = session.account.permissions.manage_other_tasks;
  const owns = (task: Task) => !task.owner_user_id || task.owner_user_id === session.userId;
  const [name, setName] = useState("");
  const [status, setStatus] = useState<string>();
  const [page, setPage] = useState(1);
  const [revision, setRevision] = useState(0);
  const [historyTaskId, setHistoryTaskId] = useState<string>();
  const [editor, setEditor] = useState<Task | "new">();
  const [busy, setBusy] = useState<Record<string, "runs" | "archive" | "enabled" | "delete">>({});
  const pendingTasks = useRef(new Set<string>());
  const keys = useRef(new Map<string, string>());
  const load = useCallback(async (signal: AbortSignal) => {
    const [list, health] = await Promise.all([sharedRead(["tasks", session.userId, name, status, page, revision], signal, s => taskApi.list({ name, status, page }, s)), sharedRead(["health", session.userId, revision], signal, s => taskApi.status(s))]);
    return { list, health, revision };
  }, [session.userId, name, status, page, revision]);
  const { data, error } = useTaskPolling(load, 10000);
  const act = async (task: Task, action: "runs" | "archive" | "enabled" | "delete") => {
    if (pendingTasks.current.has(task.id)) return;
    pendingTasks.current.add(task.id);
    const identity = `${task.id}:${task.version}:${action}`;
    if (!keys.current.has(identity)) keys.current.set(identity, createRequestId());
    setBusy(current => ({ ...current, [task.id]: action }));
    try {
      if (action === "enabled") await taskApi.enable(task, task.status !== "enabled", keys.current.get(identity)!);
      else if (action === "delete") await taskApi.remove(task, keys.current.get(identity)!);
      else await taskApi.action(task, action, keys.current.get(identity)!);
      keys.current.delete(identity);
      setRevision(n => n + 1);
      if (action === "runs") { setHistoryTaskId(undefined); onOpenConversation?.(task.conversation_id); }
      if (action === "delete") {
        setHistoryTaskId(current => current === task.id ? undefined : current);
        setEditor(current => current !== "new" && current?.id === task.id ? undefined : current);
      }
      void message.success(action === "runs" ? "已加入运行队列" : action === "archive" ? "任务已结束" : action === "delete" ? "任务已删除" : "任务启用状态已更新");
    } catch (err) {
      void message.error(err instanceof Error ? err.message : "操作失败");
      if (err instanceof ApiError && err.status > 0 && err.status < 500) keys.current.delete(identity);
    } finally {
      pendingTasks.current.delete(task.id);
      setBusy(current => { const next = { ...current }; delete next[task.id]; return next; });
    }
  };
  const enable = (task: Task) => modal.confirm({ ...confirmModal({ title: task.status === "enabled" ? "暂停后续计划？" : "恢复后续计划？", content: "已排队或执行中的运行会继续，仍可立即运行；恢复循环计划只安排未来周期，过期的一次性计划不补跑。", okText: "确认", cancelText: "返回" }), onOk: () => act(task, "enabled") });
  const archive = (task: Task) => modal.confirm({
    rootClassName: "task-archive-confirm", centered: true, width: 440, icon: null,
    styles: { container: { padding: tokens["space-6"] }, body: { padding: 0 } },
    title: "结束任务？",
    content: <div className="task-archive-content">
      <div className="task-archive-target">
        <span>任务名称</span><strong>{task.name}</strong>
        {!owns(task) && task.owner_user_id ? <><span>所属用户</span><strong>{task.owner_user_id}</strong></> : null}
      </div>
      <ul className="task-archive-impact">
        <li>保留历史结果和任务会话。</li>
        <li>取消排队中的运行，已开始的运行会继续完成。</li>
        <li>停止后续计划；结束后无法恢复、编辑或再次运行。</li>
      </ul>
    </div>,
    okText: "确认结束任务", okButtonProps: { danger: true }, cancelText: "取消", focusable: { autoFocusButton: "cancel" },
    onOk: () => act(task, "archive"),
  });
  const remove = (task: Task) => modal.confirm({
    ...deleteConfirmation({
      title: "删除任务？",
      name: task.name,
      metadata: owns(task) ? "定时任务" : `所属用户 ${task.owner_user_id}`,
      icon: <Icon name="alarm-clock" size={20} />,
      description: "删除后该任务不再调度，任务和运行记录将被删除。固定会话和已经写入的聊天记录仍保留给原用户。如果任务正在执行，会先取消本次运行，需要等它结束后再次删除。",
    }),
    onOk: () => act(task, "delete"),
  });
  return <main className="task-center">
    <WorkspaceHeader title="定时任务" icon="alarm-clock" actions={<Button className="action-secondary" icon={<Icon name="arrow-up" size={16} rotate={-90} />} onClick={onClose}>返回聊天</Button>} />
    <div className="task-center-content">
      {error && <Alert type="error" showIcon title={error} />}
      {data && !data.health.executor.ready && <Alert type="warning" showIcon title="任务调度尚未就绪" description={data.health.executor.error || "任务调度随 Web 自动启动，请稍候或检查服务状态。"} />}
      <div className="task-toolbar skill-resource-actions">
          <Input aria-label="搜索任务" placeholder="搜索任务名称" prefix={<Icon name="search" size={14} />} allowClear value={name} onChange={event => { setName(event.target.value); setPage(1); }} className="skill-search" />
          <Select aria-label="任务状态" placeholder="全部状态" allowClear value={status} onChange={v => { setStatus(v); setPage(1); }} style={{ width: 140 }} options={[{ value: "enabled", label: "已启用" }, { value: "paused", label: "已暂停" }, { value: "archived", label: "已结束" }]} />
        <div className="skill-actions-trailing"><Button type="primary" className="task-create-action" icon={<Icon name="plus" size={16} />} onClick={() => setEditor("new")}>新建任务</Button>
          <Button className="action-secondary" icon={<Icon name="refresh-cw" size={14} />} aria-label="刷新任务列表" onClick={() => setRevision(n => n + 1)} />
        </div>
      </div>
      <ResponsiveManagementTable<Task> className="task-list" tableLayout="fixed" rowKey="id" size="middle" dataSource={data?.list.items ?? []} loading={!data && !error} scroll={{ x: 1120 }} locale={{ emptyText: "还没有任务，点击新建任务开始" }}
        pagination={{ ...tablePagination, current: page, total: data?.list.total ?? 0, pageSize: 20, showSizeChanger: false, onChange: setPage }}
        columns={[
          { title: "任务名称", dataIndex: "name", ellipsis: true, width: 220, render: (v: string, task) => {
            const title = owns(task) || !task.owner_user_id ? v : `${v}（${task.owner_user_id}）`;
            return owns(task)
              ? <Button type="link" className="task-name-link" title={title} onClick={() => onOpenConversation?.(task.conversation_id)}>{v}</Button>
              : <span className="task-name-text" title={title}>{v}</span>;
          } },
          { title: "任务模型", className: "task-cell-muted", ellipsis: true, width: 180, render: (_, task) => session.modelOptions.find(m => m.id === task.definition.model_id)?.display_name ?? task.model_display_name ?? task.definition.model_id },
          { title: "执行计划", className: "task-cell-muted", ellipsis: true, width: 180, render: (_, task) => <div>{task.definition.schedule.kind === "once" ? <>一次 {task.definition.schedule.run_at ? zonedLocal(task.definition.schedule.run_at).replace("T", " ") : "—"}</> : scheduleLabel(task.definition.schedule)}</div> },
          { title: "状态", dataIndex: "status", width: 90, render: v => <StatusTag status={v} /> },
          { title: "最近一次运行", width: 240, render: (_, task) => {
            if (!task.latest_run) return "尚未运行";
            const content = <><StatusTag status={task.latest_run.status} /><TaskTime value={task.latest_run.started_at ?? task.latest_run.created_at} /></>;
            return owns(task)
              ? <Button type="link" className="task-run-link" aria-label={`查看${task.name}的运行记录，最近一次${statusNames[task.latest_run.status]}，${zonedLocal(task.latest_run.started_at ?? task.latest_run.created_at).replace("T", " ")}`} onClick={() => setHistoryTaskId(task.id)}>{content}</Button>
              : <span className="task-run-static">{content}</span>;
          } },
          { title: "下一次运行", className: "task-cell-muted", width: 170, render: (_, task) => task.status === "paused" ? "已暂停" : task.status === "archived" ? "已结束" : task.next_run_at ? <TaskTime value={task.next_run_at} /> : task.definition.schedule.kind === "once" ? "计划已结束" : task.definition.schedule.kind === "manual" ? "手动运行" : "—" },
          { title: "操作", className: "table-actions-cell", fixed: "right", width: 128, render: (_, task) => <Space size={8} className="task-actions">
            <Button type="link" className="task-action-run" disabled={!owns(task) || task.status === "archived" || Boolean(busy[task.id]) || task.has_active_run} loading={busy[task.id] === "runs"} onClick={() => void act(task, "runs")}>运行</Button>
            <Dropdown trigger={["click"]} menu={{ items: [
              { key: "conversation", label: "查看会话", disabled: !owns(task), onClick: () => onOpenConversation?.(task.conversation_id) },
              { key: "edit", label: "编辑", disabled: !owns(task) || task.status === "archived" || Boolean(busy[task.id]), onClick: () => setEditor(task) },
              { key: "enabled", label: task.status === "enabled" ? "暂停" : "恢复", disabled: !owns(task) || task.status === "archived" || Boolean(busy[task.id]), onClick: () => enable(task) },
              { type: "divider" },
              { key: "archive", label: "结束任务", danger: true, disabled: task.status === "archived" || Boolean(busy[task.id]) || (!owns(task) && !systemAdmin), onClick: () => archive(task) },
              ...(systemAdmin ? [{ key: "delete", label: "删除任务", danger: true, disabled: Boolean(busy[task.id]), onClick: () => remove(task) }] : []),
            ] }}><Button type="link" aria-label={`${task.name}更多操作`}>···</Button></Dropdown>
          </Space> },
        ]} />
    </div>
    {historyTaskId && <TaskRunsDrawer key={historyTaskId} id={historyTaskId} revision={revision} onClose={() => setHistoryTaskId(undefined)} onChanged={() => setRevision(n => n + 1)} />}
    {editor && <TaskEditor key={editor === "new" ? "new" : `${editor.id}:${editor.version}`} task={editor === "new" ? undefined : editor} onClose={() => setEditor(undefined)} onSaved={(_, conversationId) => { if (conversationId) onOpenConversation?.(conversationId); setEditor(undefined); setRevision(n => n + 1); }} />}
  </main>;
}
