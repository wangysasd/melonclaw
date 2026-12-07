# 定时任务可靠性、上下文与性能加固

状态：已完成
开始日期：2026-12-06
完成日期：2026-12-06

## 目标

修复定时任务全链路中已识别的 P0/P1/P2 工程缺陷：隔离单任务调度异常、统一无人值守限流与异常分类、修复中文历史预算与摘要韧性、消除每步全量历史查库和 $O(N^2)$ 存储读取放大、恢复后台内存上下文清理、缩小锁粒度并复用 MCP 发现缓存、统一历史时区与前端提示展示。所有改动在 `scripts/check.sh` 下通过回归与新增测试。

## 背景

在全链路审计中，发现当前定时任务（见[定时任务](../../design-docs/task-center.md)、[定时任务的当前资源与执行保护](../../design-docs/task-resources-and-execution-guards.md)）存在三类工程问题：

- **P0（稳定性与正确性）**：单任务分发异常击垮全局调度器且无脱敏异常日志；`ModelCallLimitMiddleware` / `ToolCallLimitMiddleware` 掩盖 `TaskRunControl` 导致限流落为 `execution_failed`；历史预算混用 Token 与 UTF-8 字节导致中文长任务误报超限；`complete_task` 与正文覆盖可能丢失完整报告；用户取消触发 `GraphDrained` 时文案误报优雅停服；`internet_search` 与 `invalid_tool_calls` 硬中断整次运行。
- **P1（性能与上下文效率）**：`RunHistoryProvider.hydrate` 在每次模型调用全量查表重算 SHA-256；`display_metadata.task_history` 递归纳入哈希与全列读取形成 $O(N^2)$ 放大；移除 `SummarizationMiddleware` 连带丢失纯内存 `ContextEditingMiddleware`；子 Agent 被注入全量历史；只读 `load_history` 与 `configure_task(action="inspect")` 占用全局排他 `task_lock`；清理阻塞心跳且失败未短退避；后台跳过进程内 `McpToolCache`。
- **P2（一致性与体验）**：历史消息头使用 UTC 而系统提示使用北京时间；`TaskEditor` 提示文案滞后；管理员任务列表未附带个人模型展示名；空列表和任务完成后的微小冗余查询。

## 步骤

- [x] 步骤一：隔离 `dispatch_due` 单任务异常、后台非阻塞清理与脱敏日志，修正取消原因、异常分类及 `complete_task` 正文保护（`repository/task_scheduling.py`、`services/tasks.py`、`services/task_scheduler.py`、`services/task_execution.py`、`core/task_policy.py`、`tool/task_history.py`）
- [x] 步骤二：统一历史 Token 预算与摘要字数约束/重试，剥离 `display_metadata.task_history` 哈希与查询放大，`RunHistoryProvider.hydrate` 改轻量归属校验并缓存投影消息，历史时间统一北京时间（`core/task_history.py`、`repository/task_history.py`、`services/task_history.py`）
- [x] 步骤三：无人值守移除重复的 `ModelCallLimitMiddleware`/`ToolCallLimitMiddleware`，显式保留纯内存 `ContextEditingMiddleware`，`TaskContextMiddleware` 仅挂主 Agent，统一 `internet_search` / `invalid_tool_calls` 可恢复性，接入 `McpToolCache`（`core/task_agent.py`、`middleware/task_policy.py`、`tool/task_search.py`、`api/lifespan.py`）
- [x] 步骤四：缩小 `inspect` 与 `load_history` 锁范围、避免空列表 `IN ()` 查询、为列表附带 `model_display_name` 并更新前端展示与文案（`repository/task_configuration.py`、`services/task_configuration.py`、`repository/tasks.py`、`frontend/src/api/tasks.ts`、`frontend/src/components/tasks/TaskCenter.tsx`、`frontend/src/components/tasks/TaskEditor.tsx`）
- [x] 步骤五：补充单元/集成测试、同步设计文档并执行 `scripts/check.sh` 验收

## 验收标准与验证结果（2026-12-06）

- 隔离 PostgreSQL 定向任务全量回归（使用同实例新建的临时空库 + `vector` 扩展，跑完自动删除临时库，不触碰业务库）：`tests/test_task_*.py` **183 通过，0 失败，0 跳过**（54 项 PostgreSQL 集成测试全部实测通过，涵盖真实 advisory lock、取消/完成竞态保护、多进程 Web 生命周期、`AsyncPostgresSaver` 清理、JSONB 历史投影与 DB 侧 `md5(content)` 篡改检测、`configure_task` 只读 `inspect` 与管理员列表个人 `model_display_name`）。
- 同步修复两处历史测试夹具漂移：`tests/test_task_postgres.py` 的 `database_fixture()` 补齐非任务基线升级登记；`tests/task_process_fixture.py` 的 mock `runtime` 补齐 `warmup_shared_mcp_cache` 与 `mcp_tool_cache`；`src/melonclaw/api/lifespan.py` 以 `getattr` 防御性读取 `mcp_tool_cache`。
- 全量仓库检查 `scripts/check.sh`：**全部通过**（`git diff --check`、`compileall`、全量 `pytest` 含架构依赖与文档链接校验、`ruff`、`uv lock --check`、前端 `eslint`、`tsc --noEmit`、`vitest`）。
- 真实外部 MCP 服务与真实模型供应商联调：**未运行**（需外部服务凭据）。

## 决策日志

| 日期 | 决策 | 原因 |
|---|---|---|
| 2026-12-06 | 无人值守分支仅移除全局 `ModelCallLimitMiddleware` 与无 `tool_name` 的全局 `ToolCallLimitMiddleware`，总预算统一由 `TaskRunControl` + `TaskPolicyMiddleware` 控制 | 主/子 Agent 与内部摘要/选工具共用 `TaskRunControl`，避免全局限流器掩盖错误码，同时不误伤未来按单工具配置的软限额 |
| 2026-12-06 | `source_digest` 排除 `display_metadata.task_history`，DB 侧投影 `display_metadata - 'task_history'`，且 `verify_history_access` 用 DB 侧 `md5(content)` 复核同 ID 内容完整性 | 消除追问消息中嵌套历史快照带来的 $O(N^2)$ 读写与哈希膨胀，且不引入旧协议兼容分支；部署前须按规范排空在途/排队运行 |
| 2026-12-06 | 后台 `internet_search` 远端失败改为 `ToolException`（仍 `from None` 脱敏且传播取消）；`invalid_tool_calls` 保持显式 `tool_protocol_error` 拦截 | 与 MCP 跳过收尾策略对齐；而仅含 `invalid_tool_calls` 时框架不会路由到 `ToolNode`，须显式阻断以免误落空答案或草稿成功 |
| 2026-12-06 | 历史摘要切块字节数设为 `max(128, budget * 2)`，压缩重试前扣减剩余分块与正式回答预留调用 | 兼顾中文与 ASCII 窗口，且保证重试绝不突破 `max_calls` 或侵占正式回答预算 |
| 2026-12-06 | `queue.finish()` 事务内检测 `cancel_requested_at`，已登记取消的运行按 `cancelled` 收口且不触发 `goal_completed` 暂停 | 消除执行收尾与取消提交之间的终态竞态 |

## 风险与依赖

- **不同运行环境的验证口径**：默认 `scripts/check.sh` 在未设置 `MELONCLAW_TEST_DATABASE_URL` 时会跳过 54 项依赖隔离 PostgreSQL 的任务用例；本次已额外在同实例临时空库（启用 `vector` 扩展，跑完自动 `DROP DATABASE`）中完整执行全部隔离 PostgreSQL 用例并全部通过。
- **上线窗口**：因 `source_digest` 剥离了 `display_metadata.task_history`，升级部署前应按运维规范先排空活动/排队中的定时任务再重启 Web，避免旧进程遗留的含历史追问快照的排队记录触发一次 `history_changed`。
- **外部联调**：真实外部 MCP 服务与真实模型供应商未联调（需相应凭据与外部环境）。
