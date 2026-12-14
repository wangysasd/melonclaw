# MelonClaw 架构

本文档描述代码的组织方式、依赖方向，以及几条不写在代码注释里的关键取舍。改动模块边界前请先读这里。

## 1. 顶层数据流

```
浏览器（frontend/，React + Vite）
        │  POST /api/conversations/{id}/messages  (JSON)
        ▼
api/            FastAPI 路由、请求校验、附件 multipart 上传、SSE 编码
        ▼
services/       按 Project 或普通 Conversation 解析工作区、资源、模型与能力
        ▼
agent/          按 AgentProfile 构建主子图，聊天缓存 BuiltAgent，后台每次运行重新装配
        ▼
backend/        CompositeBackend：默认 LocalShellBackend(当前工作区) + 受保护目录与有效 Skill 快照的 /skills/、/skills-user/ 路由
        ▼
output/         从图消息生成 execution 信封与已提交的 execution_snapshot
```

附件采用独立的两阶段数据流：浏览器先向 `api/routes/attachments.py` 上传到当前
Project 或普通 Conversation 的受控 `.attachments/` 目录。需要识别的文件在上传请求中等待 DeepSeek OCR。
本地文本和表格通过解析子进程生成派生 Markdown。按模型能力分流的图片可通过原附件 ID 补 OCR。
发送消息时提交附件 ID，由 `repository/attachments.py` 在消息事务中绑定，并记录本轮使用 OCR 正文的图片 ID。
hydration 按绑定的表示提供受控 Markdown 路径、图片块或 ZIP 引用。出站图片按文件版本缓存并等比缩放，
已失效的附件以可见提示交给模型。 [聊天附件处理](design-docs/chat-attachment-processing.md)

消息准备先检查幂等键并取得会话锁，再构建新运行的 Agent；已结束请求直接回放
业务消息快照。无论有无附件，user/assistant 消息对都由同一事务写入。v3 事件
投影器与执行服务共用 ExecutionProjection，用于 SSE 增量与最终落库；
会话锁仍持有到流结束，以保护同一 Checkpoint 的单执行语义。

持久化分两块，职责不重叠：

- `database/` + `repository/`：业务数据（用户、Project、Conversation、消息、审批、用户问题交互、Memory 事件）；首次建库由 `melonclaw-db-init` 创建，保留数据的结构升级由 `melonclaw-db-update` 执行。
- LangGraph Checkpointer：Agent 图状态，与业务表分离。

`tenants` 与 `users` 是一对多关系：`users.tenant_id` 是非空外键，租户角色和状态也直接保存在用户行中，不设成员关联表。服务层从已验证的 JWT 身份读取用户唯一且有效的租户归属，生成 Agent 和 Memory 的运行上下文。Tenant Memory 按这个租户 ID 分区并按用户租户角色授权；Memory 操作会再次核对运行上下文与数据库归属。当前 system/admin 可通过用户管理接口编辑目标用户的租户归属；后续业务请求会重新解析有效归属，不从客户端指定运行租户。

**身份决定租户隔离的实际强度。** `api/app.py` 通过全局 `require_session` 依赖统一保护 JSON、上传、下载和 SSE；请求中的 `user_id` 与 `X-Melonclaw-User` 仅作 JWT 身份断言，不得覆盖服务端身份，附件的 `api/identity.py` 同样读取已验证会话。仅 profile=dev 开放全员显式切换任意有效用户（含 admin），仍不能作为生产用户间权限隔离；共享环境还须隔离 Agent 的文件与 Shell 能力，`LocalShellBackend` 不是安全沙箱。普通业务请求不得用 `tenant_id` 指定运行上下文；管理用户资料的创建／编辑接口可以提交目标 tenant_id，后端验证租户有效性。运行租户始终从服务端用户记录解析。账户与会话流程见[登录设计](design-docs/user-management-login.md)。

Conversation 的主键是 `chat_conversations.id`，表内没有重复的 `conversation_id` 列；
消息、审批、用户问题和附件关系表使用 `conversation_id` 外键引用它。Conversation 归属由
`user_id + project_id` 确定：`project_id IS NULL` 表示普通会话，工作区为
`conversations/<conversation_id>`；非空时工作区为项目的 `workdir_path`，同一项目内的会话共享文件，
但仍各自使用独立的消息序列和 Checkpoint。项目和普通会话的附件分别由
`chat_attachments.project_id` 与 `owner_conversation_id` 表示，数据库 CHECK 保证恰有一个归属。
项目与会话各自持久化 `is_pinned` 供侧栏排序；删除使用 `status=deleted` 逻辑删除，读取时过滤已删除项目及其会话，保留跨数据库、Checkpoint 和文件系统的原始数据以避免非原子清理。
会话列表的 `task_only` 筛选沿 API → ChatService → ConversationService → Repository 传递；仓储在排序与分页前限制关联任务非空，继续复用用户、当前租户、会话与项目可见性条件。不按任务是否运行筛选，暂停和归档任务的有效会话仍可读取。
普通会话加入项目时保留会话 ID、消息和 Checkpoint；先把该会话独享工作区里的普通文件、artifacts 和已登记附件复制到目标项目工作区，再在事务中把 Conversation 与附件归属切为项目。移动成功后清理原目录，后续运行只走项目工作区。任务固定会话不支持移入项目；项目内会话不支持再次移动；目标同名文件、运行中的会话和未提交附件会阻止移动。无需新增表列或历史数据兼容读取分支。

模型消息的原始 v3 content-block 事件由 `output/model_activity.py` 按顺序读取：文本及 reasoning 内容增量完整进入脱敏步骤投影，不再删除 `<think>` 块或按正文 JSON 形状判断内部消息。内部工具选择器调用通过公开 `TAG_NOSTREAM` 在 messages 投影源头隔离；阶段由中间件的 `runtime.stream_writer` 发出，`output/events.py` 注册 v3 `CustomTransformer`，仅转发根命名空间的选择工具/等待模型阶段。当前锁定的 LangGraph 1.2.25 不将调用 tags/metadata 挂到消息对象，不能通过消息私有字段识别选择器。工具参数只报告阶段，不把未完成参数当成已执行工具。

## 2. 模块职责

| 包 | 职责 | 典型文件 |
|---|---|---|
| `core/` | 配置、模型、运行上下文、提示词、审批策略、工具目录状态与协议 | `config.py`、`agent_context.py`、`hitl.py`、`user_input.py` |
| `agent/` | 组装聊天与后台主子图、运行控制、工具分类和构建结果 | `chat.py`、`task.py`、`controls.py`、`directory.py`、`profile.py` |
| `database/` | 连接、表结构定义、建表与完整性校验、常量 | `schema.py`、`schema_validation.py`、`constants.py` |
| `repository/` | 业务数据的读写、事务边界、会话锁、上下文与用户解析 | `repository.py`、`conversations.py`、`attachments.py`、`user_interactions.py`、`locks.py`、`bootstrap.py` |
| `parsers/` | 附件扩展名/MIME/容器安全校验，以及受控文档到 Markdown 派生文件的解析 | `validation.py`、`documents.py` |
| `storage/` | 当前工作区内附件原文、派生文件与临时文件的受控路径映射和发布 | `attachments.py` |
| `services/` | 用例编排：执行、执行收尾、用户问题恢复、会话、技能、运行时资源管理 | `execution.py`、`execution_finalize.py`、`user_input_execution.py`、`runtime.py`、`chat.py`、`skills.py` |
| `api/` | HTTP 边界：路由、Schema、错误映射、SSE 编码、应用生命周期 | `app.py`、`routes/*`（含 `user_input.py`）、`schemas.py`、`sse.py` |
| `output/` | 通过当前 Deep Agents v3 事件投影提取模型完整文本，并把根 Agent 的每次 AIMessage 投影成有序 assistant steps；子 Agent 观测按真实父调用归入执行快照 | `events.py`、`model_activity.py`、`assistant_steps.py`、`formatting.py` |
| `memory/` | Global / Tenant / User 三级长期记忆的中间件、工具与服务 | `service.py`、`middleware.py`、`tools.py` |
| `middleware/` | Agent 中间件：文件操作顺序、工具动态选择、用户提问批次护栏、任务预算与运行控制 | `file_ordering.py`、`tool_selection.py`、`user_input_guard.py`、`task_budget.py`、`summarization.py`、`todo.py` |
| `backend/` | Deep Agents Backend 的构造与路径路由 | `factory.py` |
| `tool/` | 注入 Agent 的工具（DeepSeek 联网搜索与网页读取、MCP 目录、受控 Skill 安装） | `tools.py`、`search.py` |

## 3. 依赖方向

**每个包只允许依赖下表“可以依赖”列中的包。** 反向依赖由 `tests/test_architecture.py` 强制，违反会让检查失败。

同包导入允许，表中只列可依赖的兄弟包。其余边均由 `FORBIDDEN_IMPORTS` 禁止。导入检查包含包级重导出、相对导入和函数内导入。

| 包 | 可以依赖 |
|---|---|
| core、parsers、storage | 各自不依赖任何兄弟包 |
| database、output、tool | core |
| repository | core、database |
| memory | core、database、repository |
| backend | core、memory |
| middleware | core、memory、output |
| agent | core、backend、memory、middleware、tool、output |
| services | 除 api 外的全部业务包，包括 agent |
| api | 除 agent 外的全部业务包，装配经 services 进入 |

补充规则（同样由测试强制）：**`api/` 只能被入口文件 `main_web.py` 导入**，业务包不得反向引用 Web 层。包根入口同样不能直接导入 `agent/`。纯连接地址规则由 `core/database_url.py` 提供，当前向量维度由 `core/knowledge_vector.py` 共享，建表和连接仍留在 database。

命令注册与 API 导入许可是两个独立集合。`pyproject.toml` 注册以下五个命令；架构测试的 `API_ENTRY_FILES` 仅允许包根目录的 `main_web.py`，其他目录中的同名文件也不获得例外。

| 命令 | 入口模块 | 职责 |
|---|---|---|
| `melonclaw-web` | `main_web.py` | Web 服务组装与启动 |
| `melonclaw-db-init` | `main_db_init.py` | 首次建库、种子和持久化组件初始化 |
| `melonclaw-db-update` | `main_db_update.py` | 执行已登记的保留数据升级 |
| `melonclaw-admin-password` | `main_admin_password.py` | 交互设置管理员密码 |
| `melonclaw-resources` | `main_resources.py` | 内置资源安装与持久目录迁移 |

依赖表由 tests/test_architecture.py 复核。目录登记与禁止表的键必须一致，根入口另计。扫描包括函数内、条件分支、别名和相对导入，不推断动态字符串。每个 Python 源文件上限 900 行（含注释和空行），接近上限时优先识别独立事务、转换或策略边界。复杂度抽样及局限见[复验记录](exec-plans/completed/2026-12-13-phase6.md)。

### 装配边界

`core` 提供基础类型、配置和纯策略。只有 `services` 导入 `agent` 装配包。构建结果持有真实图、已解析模型、只读 Skill 引用、用量开关和 MCP 瞬态故障标志。服务层把图和用量开关显式传给输出层。后台主子共用本次运行的停止控制，聊天缓存不保存执行预算或中断上下文。

## 4. 横切关注点只从固定入口进入

| 关注点 | 唯一入口 | 说明 |
|---|---|---|
| 配置与环境变量 | `core/config.py` 的 `Settings` / `load_settings()`；Web 监听地址由同文件 `web_bind()` 解析 | 新增环境变量在这里解析，不要在各模块直接读 `os.environ`（`MELONCLAW_*` 风格）。`MELONCLAW_HOST` / `MELONCLAW_PORT` 只服务进程绑定，不进入 Settings，也不创建数据目录 |
| 模型与能力 | `core/model_catalog.py` 的 `ResolvedModel` + 目录条目转换；模型目录以 `model_providers` + `model_configs` 两张表为唯一事实来源（供应商持有 base_url/api_key/模型列表端点，模型经 `provider_key` 引用供应商；db-init 只写无凭据、未启用的供应商模板，不创建模型），runtime 按 user_id 查可见行并联查供应商行 | 请求只能提交目录模型键 model_key，不接受前端传任意模型名；`model_providers.api_key` 只写不回读，模型停用或缺少有效 Key 时不可用，全局模型另受供应商开关控制；模型／供应商／Key 写入统一发布内存资源版本，下一次准备时旧 Agent 缓存失效；DB 无可用行时返回空选择并提示配置；Agent 构建必须显式接收数据库解析后的模型 |
| 模型实例 | `core/chat_model.py` 的 `build_chat_model()` | 所有 provider（含 custom）统一经此构造 |
| MCP 服务定义 | `services/mcp.py` 的运行时装配（配置通过 Web 页面写入 `mcp_servers` 表） | 无 MCP 时必须能正常启动；user scope 仅 http/sse 且禁止 `${VAR}`，global scope 允许 stdio 与 `${VAR}`（管理员发布） |
| 长期记忆 | `memory/` 的 `MemoryService` | 写入必须经过它的固定工具与审计，不直接写 Store |
| HITL 与副作用工具 | `core/hitl.py` 的审批清单 + `FilesystemPermission`；用户问题由 `tool/user_input.py` 的 `interrupt()` 进入同一 Checkpoint，`services/hitl.py` 分别构造两种恢复命令 | write_file、edit_file、delete 免逐次审批，仍受 FilesystemPermission 路径规则限制；固定工具审批保留 Skill 安装、MCP 测试和安装、环境变量确认；Shell 沿用受信任本地开发免审批例外；缺少关键用户决策时 Agent 可暂停等待回答；审批恢复必须绑定当前 `approval_batch_id` 与 `assistant_message_id`；用户问题的唯一出口是一次真正的 `Command(resume=...)`，答案可以是选项/文本，也可以是 `{"type": "cancelled"}`（用户跳过或 TTL 过期后由 `services/user_input_execution.py` 代答），只改 `user_interactions` 状态不会解除 Checkpoint 挂起；答案已收但本轮没跑完时账本会被标成 `recovery_required` 并且**禁止自动重放**（不知道副作用执行到哪一步），此时历史表现为失败，唯一的解锁入口是用户发新消息——那时服务层会先代答取消、把 Checkpoint 叫醒收尾 |
| 业务数据持久化 | `repository/` 的 `BusinessRepository` | `services/` 不直接写 SQL |
| Skill 资源 | `services/skills.py` 解析正文；`skill_state.py` 统一有效状态；`skill_import.py` 导入更新；`skill_operations.py` 文件日志恢复；`skill_index.py` 索引重建 | 正文在文件系统，DB 保存归属、启停、版本和来源。持久草稿与内容提交受同数据根文件锁保护；更新保留 ID/偏好，删除先隔离目录。管理、Picker 和 Agent 共用有效状态；`skill_snapshot.py` 固定有效目录内容与摘要，`middleware/skill_refresh.py` 每轮刷新 Checkpoint 摘要。详见 [Skill 生命周期](design-docs/skill-lifecycle.md)。 |
| Skill/模型资源管理 | `services/resource_service.py` | 权限矩阵在这里强制执行：global 资源仅 admin/owner 可管理，user 资源仅创建者（含 admin）可动 |
| HTTP 身份 | `api/auth.py` 的 `require_session()` | 统一验证 JWT、来源和页面身份断言；附件由 `api/identity.py` 读取已验证身份。管理授权按当前 system/admin，业务入口在共享账户锁内要求租户启用，服务层校验资源归属。写操作结束后 `api/audit.py` 追加审计文件，不写业务表；写入失败只记警告，并按配置后台通知，见 [安全审计日志](design-docs/security-audit-log.md) |

投诉举报走 `api/routes/reports.py` → `services/reports.py` → `repository/reports.py`。匿名提交和查询是公开路径，其余请求仍经 `require_session()`。管理操作挂在 `/api/admin/reports`，沿用 system/admin 检查。知识库整库停用继续走原知识库接口。详见 [投诉举报与反馈](design-docs/reports.md)。

凭据相关有一条硬规则：`DEEPSEEK_API_KEY`、`DATABASE_URL`、`LANGFUSE_SECRET_KEY` 等应用自身凭据**不能**注入给 Agent 执行的命令；系统基础环境与禁止注入规则集中在 `core/defaults.py`，Skill 业务变量只由数据库共享／个人资源解析，不从 `.env` 透传。

### 聊天安装 Skill 与教程

聊天生成入口 `prepare_skill_creation` 与安装工具共用 provider 和确认审批。`services/skill_creation.py` 校验至多 32 文件、64000 UTF-8 字节的 SKILL.md/文本参考并打包；`services/skill_install.py` 绑定身份、会话和 generated 来源，复用 SkillImportService 与 SkillOperations。内置 skill-creator 负责内容提炼，服务端按 admin/owner global、member user 决定目录与数据库归属，不增加 HTTP 回环或数据写入旁路。详见 [聊天生成设计](design-docs/chat-skill-creation.md)。

`ChatService` 向 runtime 注入 `ChatSkillInstallService` provider，`agent/chat.py` 使用 `tool/skill_install.py` 的协议创建准备和确认工具。身份由 `ToolRuntime` 的 `AgentContext.user_id/tenant_id/conversation_id/project_id` 提供，每次执行重新查询用户、会话与项目；模型不提供身份。聊天与页面共用导入服务，confirm 通过 `core/hitl.py` 审批，按草稿核对完整清单及会话，不进入 PTC。ZIP 附件使用 archive 类型，仓储绑定时无需文档解析或视觉模型，hydration 仅传附件 ID。安装并启用在原操作日志 ready 提交中完成，下一轮快照生效。教程通过现有内置索引默认启用。详见 [设计与边界](design-docs/chat-skill-install.md)。

聊天批量同步由 `prepare_skill_batch` / `confirm_skill_batch` 复用原 Skill 导入服务：公网 HTTPS 下载按 DNS 校验并固定连接 IP，受控展开 `skills/` 子 ZIP；按当前 scope 与包内 name 自动更新，同名不同内容显式冲突，相同内容跳过。保留资源身份、启用状态和原提交/恢复/资源失效边界；批量各项独立提交，正式写入须 HITL，均不进 PTC。混合输入先提取并脱敏多项环境变量，复用 environment_operations 保存同范围 change 列表，一次审批、同一事务保存与幂等回执；技能与变量独立提交。详见[聊天安装设计](design-docs/chat-skill-install.md)。

### Agent 运行控制

`agent/profile.py` 定义不可变角色策略和 `BuiltAgent`。runtime 缓存聊天构建结果，服务层显式传递图、用量开关、解析模型及 Skill 引用。MCP 瞬态失败不回填缓存。后台独立装配且同次运行共用控制对象。

`agent/controls.py` 是主/子 Agent 运行中间件组装入口，配置统一来自 `core/config.py`。模型窗口从 `model_configs.context_window` 进入 ResolvedModel，默认 1,000,000；压缩阈值为当前窗口乘 `.env` 的比例（默认 0.8），主/子 Agent 与上下文观测使用同一窗口。API 和资源管理 UI 支持创建/编辑，配置版本递增使缓存失效。`middleware/summarization.py` 按官方 SummarizationMiddleware 名称替换默认实例，在官方计数前复用工具池的请求过滤，并可选经官方 `ContextEditingMiddleware`（`ClearToolUsesEdit`）在请求副本上先行清理早期工具输出；摘要算法、offload 和溢出恢复仍由官方实现负责。普通聊天主 Agent 按配置挂载 `SummarizationToolMiddleware` 提供 `compact_conversation` 主动压缩工具（免逐次审批、不进 PTC，子 Agent 与无人值守任务不挂载）。官方 ModelRetryMiddleware、ToolRetryMiddleware、ToolErrorMiddleware、ModelCallLimitMiddleware、ToolCallLimitMiddleware 和 TodoListMiddleware 分别负责模型瞬时重试、只读联网工具瞬时重试、可恢复工具异常脱敏收敛、全局硬限额与单工具软限额（`internet_search`/`web_fetch`/`eval` 及主 Agent `task`，`exit_behavior="continue"`）和任务清单；`core/tool_redaction.py` 的 `ToolResultRedactionMiddleware`（基于 `langchain.agents.middleware` 的 `PIIMatch` / `apply_strategy`）在 `wrap_tool_call` 返回前及仅作用于 `tools` 通道的 `StreamTransformer` 中同步脱敏凭据，确保历史 Checkpoint、出站模型入参、大结果落盘和 v3 工具 SSE 均不出现原始凭据且不缓冲 AI 正文流，`output/formatting.py` 的 `sanitize_text` 同步复用其通用凭据检测。Todo 关闭时由 `middleware/todo.py` 显式替换默认 Todo 插槽，不注入工具或提示词，并清空旧清单；主/子 Agent 均覆盖模型 profile 的自动注入。`middleware/task_budget.py` 用私有状态把官方 thread 计数（含单工具计数）按业务用户消息分段，审批恢复不重置。供应商 SDK 重试关闭，模型边界保留 ContextOverflowError 并禁止已输出流的重放。

`middleware/usage_observation.py` 估算模型出站上下文；`core/model_usage.py` 以每次执行独立 callback 采集包括内部调用的 token 用量。`output/events.py` 负责安全事件输出，`output/execution_projection.py` 负责按调用 ID 合并并随 execution_snapshot 持久化。没有新增表或业务数据旁路。活跃图执行通过 `core/run_control.py` 登记 `langgraph.runtime.RunControl`，服务停服时优先通知协作式排空（在 superstep 边界保存 Checkpoint 后抛出 `GraphDrained` 并按取消态收尾，超时再兜底取消）；`core/tracing.py` 在启用监控时同步注册框架级 `TracePolicy`（关闭正文采集时用 `omit_payload`，开启时复用 `redact_data` 在中间件源头脱敏）。详见 [运行控制设计](design-docs/agent-runtime-controls.md)。

## 5. 关键取舍与历史教训

### 5.1 `LocalShellBackend` 不是安全沙箱

默认后端允许本地文件和 Shell 能力，只适合本机开发。面向共享或不受信任用户部署前，必须替换为受控 SandboxBackend 或独立解析服务。

Deep Agents 0.7 对带 `execute` 能力的 backend 不支持默认路径上的
`FilesystemPermission`。因此 `/.attachments/` 和 `/.artifacts/` 被路由到不提供
Shell 执行的 `FilesystemBackend`，附件原文、派生目录和运行时 artifacts 的工具权限
可以继续生效；`execute` 始终只委托给默认工作区 backend。当前 `core/hitl.py` 的 write_file、edit_file、delete 免逐次审批，Shell 沿用免审批开发例外；文件工具仍受上述路径规则限制，Skill 安装、MCP 测试和安装继续审批。主/子 Agent 共用文件工具指引，不通过 ask_user 请求文件调用批准，缺少关键任务信息仍可提问。仅限受信任开发环境。这个
路由不能把本机 Shell 变成沙箱，生产部署仍需替换默认 backend。

### 5.2 不要依赖上游框架按类型推断能力

DeepSeek / MiniMax 都通过 `ChatOpenAI` 适配。`deepagents` 会把 `ChatOpenAI` 这一类**按类名**判定为“能接受非 PDF 文件块”，从而绕过按模型能力（`ModelProfile`）做的门控；而 `ChatOpenAI` 的能力表只收录 `gpt-*` 系列，我们的模型名拿不到能力声明，所有门控默认放行。

结论：**涉及模型能力的判断，必须由本仓库显式声明，不能依赖框架自动推导。** 当前实现与验证依据见[附件模型能力边界](design-docs/chat-attachments.md#模型能力与请求副本)。

### 5.3 内容块转换是框架职责，路由是应用职责

标准内容块到各家 provider 请求体的转换由 LangChain 提供；“该不该发这种块”和“被拒之后怎么降级”属于应用层职责。第三方非标准推理协议是例外：管理员通过供应商高级配置内的格式下拉框或扩展 JSON 声明协议，两者共用 `extra_config._melonclaw.reasoning_format`。`core/reasoning.py` 解析该声明，省略时默认 `openai`，本地 `_melonclaw` 字段在出站前剥离；`core/chat_model.py` 同时适配响应增量、完整消息和下一次请求。原始推理字段保存在 Checkpoint，展示只使用脱敏限长的有序内容块；签名、加密片段不进入 UI，也不从展示快照重建模型历史。

### 聊天执行数据流

`services/execution.py` 在一次尝试内共用一个 ExecutionProjection。所有步骤和展示观测从同一实例冻结，在中断、结束或失败时写 `chat_messages.execution_snapshot`，成功提交后才发布权威结果。历史、Checkpoint 恢复与幂等重放复用快照。前端按 [执行投影与快照](design-docs/execution-projection.md) 解码，SSE 数字 id 只用于传输去重。版本升级要求单进程停写和前后端同批切换。

### 5.3.1 回复流畅性与会话内工具选择

`agent/directory.py` 按角色从已授权工具中分离固定项。候选数不超过 `settings.tool_pool_size` 时全部直出，仅通过 DirectToolsMiddleware 清理旧池和未决回执。超过阈值时才注册发现工具、创建选择器，并启用以下流程。

`core/tool_catalog.py` 定义请求 ID、目录摘要和 Checkpoint 工具池；`tool/tool_discovery.py` 的 `find_tools` 提交能力需求或真实工具名称，不执行候选工具。提供 `tool_names` 时直接校验当前授权目录，未知名称整批拒绝；否则委托官方选择器。before_model 按稳定消息 ID 替换对应 tool_call_id 的 queued 回执，向模型报告最终加载状态、已加载名称和当前池；并行请求按最终容量结果报告，不把加载视为业务调用成功。`middleware/tool_selection.py` 在 before_model 统一处理本消息预算内的待处理请求，委托官方 `LLMToolSelectorMiddleware`，其 handler 只收集工具名，不调用主模型。选择参数使用需求文本而非原始用户消息。池与已处理 ID 在模型执行前落入 Checkpoint；跨消息复用，审批恢复不重新选择。容量有限，最近选择/实际请求的工具优先保留。目录摘要覆盖已授权工具名称、描述和 schema；变化清池，旧请求不自动重放。共享 Project Agent 实例不保存会话状态，主/子 Agent 显式装配工具池 middleware，PrivateStateAttr 阻止父子池传播。主/子 Agent 及无人值守分支统一将 `ToolPoolMiddleware` 置于 `StaticSkillsMiddleware` 之前，普通聊天主/子 Agent 均在 `StaticSkillsMiddleware` 之前挂载 `SkillFilterMiddleware`，并为 `StaticSkillsMiddleware` 注入严格按当前授权目录与作用域白名单精确匹配的 `SkillToolResolver`（`middleware/skill_refresh.py`）；读取声明了 `metadata.include_tools` 的可见 `SKILL.md` 后，由官方 `SkillsMiddleware` 自动按需披露对应已授权工具，免去一次 `find_tools` 往返且不扩大授权或破坏 `SkillFilterMiddleware`、`TaskPolicyMiddleware`、HITL 与子 Agent 排除边界。超时、结构化输出失败保留旧池且发出降级阶段，不输出异常细节；取消向上传播。不扩大 MCP 白名单、HITL 或 PTC。池容量、单次扩充、每消息预算和超时均从 `core/config.py` 进入，详见 [按需工具池](design-docs/on-demand-tool-pool.md)。

`output/events.py` 并发排空各 ToolCallStream，快工具结果不等待慢工具。生成调用仅标记 queued；观测工具执行才记开始时间，耗时用单调时钟。`output/execution_projection.py` 保存阶段耗时及子 Agent 展示轨迹；准备阶段仍在 SSE 之前，错误保持 HTTP 语义。`output/stream_redaction.py` 在连续增量之间识别凭据，普通正文不作整段缓冲。SSE 与最终 `execution_snapshot.steps[].content_blocks` 同时保留正文/推理顺序；细节见 [回复流畅性与推理协议](design-docs/custom-models.md)。

### 5.4 消息长度的双重约束

- 业务侧：`MessageRequest.content` 限制 1–12000 字符。
- 框架侧：`read_file` 等工具结果有 token 阈值，超限会被截断或改成文件引用。两端都要考虑，不要只按其中一侧设计。

### 5.5 错误响应的脱敏边界

`api/errors.py` 的 `error_response` 会对异常文本调用 `output/formatting.py` 的 `sanitize_text`，但它只脱敏环境变量、Token 和授权字段的值，**不管文件系统路径**。而 `shutil`、`open()`、`os` 抛出的原生异常恰好都带完整绝对路径。所以任何会被交给 `error_response` 的异常都不得携带宿主机路径：涉及文件的写操作要在调用前显式检查并抛业务异常（如下载 Skill 前先确认源目录存在），不要让原生异常冒到 API 边界。同理，用户能自己纠正的失败（如已选技能在执行前被移除）应通过异常上的 `status_code` 映射成 4xx，而不是落到默认的 500 让前端当成服务端故障重试。

## 6. 数据库变更流程

`database/schema.py` 是新数据库当前结构的唯一事实来源；数据库维护分为首次／重建初始化与保留数据升级。

1. 首次上线或重大变更决定放弃历史数据时，在空数据库执行 `uv run melonclaw-db-init`。它用 `metadata.create_all` 建业务表，并准备 Checkpoint、Memory Store 和初始种子；不主动清库。
2. 新功能需调整现有数据库且保留历史数据时，新增有序升级脚本到 `database/updates/`，通过 `uv run melonclaw-db-update` 执行。升级 ID 与成功步骤保存在 `melonclaw_schema_updates`；DDL、必要的数据补齐和该 ID 在同一事务提交。重复运行会跳过已成功步骤。升级须校验前置表／数据状态，失败时事务回滚，不在业务读取路径添加旧结构兜底。
3. 服务启动时 `verify_schema` 只校验，不自动建表或升级。缺少基础用户／租户表时提示 db-init；现有数据库缺少新对象或列时提示 db-update。

`metadata.create_all` 只建缺失对象，从不 ALTER 已有表。保留数据升级必须显式维护版本化脚本；完成升级后由 `verify_schema` 对 `BUSINESS_TABLES` 逐表比对当前列。**业务表和资源表都必须登记在 `database/constants.py` 的 `BUSINESS_TABLES`**：漏登记会让漂移延迟到其他数据库操作才暴露。新数据库仍直接按 `schema.py` 创建。

保留历史的更新在目标 schema 取得事务咨询锁，校验账本前缀。未登记的升级和最终业务校验同事务完成。框架存储另行校验。显式四表重建只在全新目标操作，不走普通初始化种子流程。详见[数据库切换与回退](database-cutover.md)。

## 7. 跨领域边界

| 操作 | 数据与失败边界 |
|---|---|
| [模型解析](design-docs/custom-models.md) | API 的 model_id 为目录原键。终态可读展示快照，后续执行重新授权。个人模型不借用共享凭据 |
| [资源写入](design-docs/environment-and-preparation.md) | repository/resource_versions.py 的 resource_change 在提交后发布作用域失效。发布期阻止旧读，构建后再次校验代次。热命中不重查资源版本、扫描 Skill 或解析模型 |
| [账户](design-docs/user-management-login.md) | 慢 I/O 外释放身份检查连接，写事务内重验权限及版本。账号管理独占与业务共享保护不能替代长会话锁 |
| [审批和提问](design-docs/user-input-hitl.md) | 历史 GET 读取待交互投影。恢复在锁内重验，图和业务投影异常由独立对账处理。审批与问题使用各自命令 |
| [后台任务](design-docs/task-resources-and-execution-guards.md) | 单 Web 进程内调度，锁连接丢失即停。按当前权限重建，主子共享终止信号、额度与截止时间。只读 Skill，禁止宿主文件、Shell、产物、PTC 和交互 |
| [知识库](design-docs/knowledge-base.md) | 固定嵌入配置经 core/config.py 进入 core/knowledge_embedding.py。维度必须匹配 vector(1024)。OCR 走 core/knowledge_ocr.py。按当前 ACL 和修订复核授权，不从聊天模型选择 |
| [监控](design-docs/langfuse-tracing.md) | core/tracing.py 只给运行副本附加追踪，缓存和业务表不保存追踪副作用 |
| [持久文件](design-docs/persistent-user-files.md) | 数据根、工作区与源码分开。目录发布与 SQL 跨介质，依靠操作日志对账与只读版本快照保护运行中任务 |

完整业务入口见[设计索引](design-docs/index.md)。
