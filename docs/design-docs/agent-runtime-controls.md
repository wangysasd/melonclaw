# Agent 运行控制与用量观测

状态：已实现
## 角色与运行状态

`agent/profile.py` 的 AgentProfile 用场景和层级确定控制器、排除项与任务白名单。服务端身份、项目、授权资源和客户端能力在装配时另行判断。四个角色各自建立中间件，工具分类遵循[按需工具池](on-demand-tool-pool.md)。

| 角色 | 执行与上下文 | 交互与预算 |
|---|---|---|
| 普通主聊天 | 工作区、受限 Skill、授权 MCP、可选 Memory 和附件，官方摘要与按需手动压缩 | 仅有能力时注册 ask_user 和整批护栏。非项目可配置当前任务。GenUI 每消息限额，按开关提供 QuickJS |
| 普通子 Agent | 工作区及授权资源独立过滤，保留摘要、路径顺序、空工具名与无效参数纠正 | 无再委派、提问、GenUI、Env、任务配置、手动压缩和解释器。Skill 和 MCP 管理仍需对应审批 |
| 后台主 Agent | 无工作区或 Shell，只读当前授权 Skill，授权搜索与 MCP，按任务读取历史 | 可委派，具备任务历史服务时可显式报告完成，无交互、审批或 PTC |
| 后台子 Agent | 同次任务的只读边界，独立工具可见性，不能再委派或报告完成 | 与主图共用模型、工具、发现额度、截止时间和停止信号 |

主子聊天分别按业务消息重置计数，保留 TaskBudget 和 InvalidToolCallRecovery。一般脱敏关闭时主图仍执行 GenUI 预算与强制凭据清理。后台每次新建线程，TaskPolicy 在提交响应前整批拒绝未授权或畸形调用，并再次检查执行。后台用同名空实现占住框架摘要槽位，防止隐式写入文件，在历史、工具、Skill 和上下文编辑之后检查窗口。关闭 TODO 时同样用同名空实现阻止框架补装。

`BuiltAgent` 显式返回 graph、resolved_model、usage_enabled、mcp_failed 和只读 Skill 引用。共享图不携带某次执行的消息预算、审批或追踪副本。后台不缓存图。聊天按会话 Checkpoint 恢复，重验身份与资源，提问和审批分别恢复。

## 背景与目标

长会话需要提前压缩上下文；复杂任务需要任务清单；异常重试、调用循环和隐藏模型调用需要明确预算与观测。沿用 Deep Agents 官方组件，不增加模型配置来源或数据库表。

## 方案与配置

`core/config.py` 是唯一配置入口，`.env.example` 与本地 `.env` 列出 `MELONCLAW_AGENT_*` 参数。模型名称、连接和凭据仍只从数据库解析；窗口由数据库 `model_configs.context_window` 提供，默认 1,000,000 tokens（十进制 1M），模型管理 UI 和创建/编辑 API 可修改。移除全局窗口环境变量；管理员修改内置模型，普通用户修改自己的个人模型。

| 参数后缀 | 默认值 | 含义 |
|---|---|---|
| OUTPUT_RESERVE | 4096 | 输入预算之外预留的输出 tokens，同时限制请求输出 |
| SUMMARY_TRIGGER_RATIO | 0.8 | 触发阈值比例：`model.context_window*ratio` |
| SUMMARY_KEEP_TOKENS | 4096 | 摘要时保留的近期消息 token 预算 |
| CONTEXT_EDITING_ENABLED | true | 达到阈值时先清理早期大体积工具输出 |
| CONTEXT_EDITING_TRIGGER_RATIO | 0.55 | 旧工具输出清理比例（须小于 `SUMMARY_TRIGGER_RATIO`） |
| CONTEXT_EDITING_KEEP | 3 | 清理时保留最近多少次工具调用的完整输出 |
| COMPACT_TOOL_ENABLED | true | 向普通聊天主 Agent 暴露 `compact_conversation` 主动压缩工具 |
| MODEL_CALL_LIMIT | 1000 | 每任务、每个 Agent 的成功模型步骤上限 |
| TOOL_CALL_LIMIT | 5000 | 每任务、每个 Agent 的工具调用预算 |
| SEARCH_TOOL_CALL_LIMIT | 20 | 单条消息 `internet_search` 软上限（0 禁用，超限温和降级） |
| FETCH_TOOL_CALL_LIMIT | 20 | 单条消息 `web_fetch` 软上限（0 禁用，超限温和降级） |
| EVAL_TOOL_CALL_LIMIT | 20 | 单条消息 `eval` 软上限（0 禁用，超限温和降级） |
| TASK_TOOL_CALL_LIMIT | 10 | 单条消息主 Agent 子任务委派 `task` 软上限（0 禁用，超限温和降级） |
| TOOL_RESULT_PII_REDACTION_ENABLED | true | 工具结果入模前脱敏常见凭据与已知应用密钥 |
| RETRY_MAX_RETRIES | 2 | 初次请求以外的重试次数 |
| RETRY_INITIAL_DELAY | 1 | 初始退避秒数 |
| RETRY_MAX_DELAY | 10 | 最大退避秒数 |
| TOOL_RETRY_MAX_RETRIES | 2 | 只读联网工具瞬时错误的额外重试次数（0 禁用） |
| TOOL_RETRY_INITIAL_DELAY | 1 | 工具首次重试等待秒数 |
| TOOL_RETRY_MAX_DELAY | 5 | 工具最大重试等待秒数 |
| USAGE_ENABLED | true | 采集模型用量与上下文估算 |
| TODO_ENABLED | true | 注入官方 write_todos |

默认窗口 1,000,000 对应 800,000 tokens 摘要阈值；128,000 对应 102,400。数据库列非空且有正值约束，API/服务校验正整数及 Integer 范围。保留预算必须小于当前模型阈值，阈值加输出预留不能超过窗口；Agent 组装前校验，错误配置在工具加载前拒绝。窗口进入 ResolvedModel、公开模型信息和请求 profile，模型编辑按现有版本递增规则使 Agent 缓存失效。

## 组装与数据流

2026-10-16 将默认模型/工具预算从 30/100 提高到 1000/5000；已有环境文件需同步显式配置并重启 Web。`core/prompts.py` 的共用取数指引进入普通聊天主/子 Agent 和后台主/子 Agent：同一数据项、同一目标范围首次失败或为空后，核对工具说明与参数最多再尝试一次，仍缺失则说明日期、来源与原因并继续可交付部分；不以更换工具或参数继续试探，鉴权/权限不足直接说明。该指引由模型遵循，不增加程序强制的取数计数器，不改变有副作用工具或模型瞬时错误的重试边界；调用硬上限保持 error 行为。

`agent/controls.py` 对普通聊天主 Agent 和通用子 Agent 分别创建官方摘要、调用限额、重试和 Todo 实例。`middleware/summarization.py` 在大目录模式下于官方摘要算法前复用 `ToolPoolMiddleware.filter_request`，按 Checkpoint 中的工具池过滤目录，并在启用 `ContextEditingMiddleware`（`ClearToolUsesEdit`）时先在请求副本上折叠超过清理阈值的早期工具输出（保留最近若干次以及 `find_tools`/`write_todos`/`ask_user`/`compact_conversation` 等状态工具，不改写 Checkpoint）；清理后仍超 80% 阈值才触发官方整段摘要。该扩展沿用官方名称，原位替换框架默认摘要实例；不叠加第二套，也不靠调整传入列表顺序改变官方插槽位置。普通聊天主 Agent 在 `COMPACT_TOOL_ENABLED=true` 时额外挂载官方 `SummarizationToolMiddleware` 暴露 `compact_conversation` 主动压缩工具（复用同一摘要与 offload 实例）；子 Agent 与无人值守任务不挂载该工具。摘要模型打 `nostream` 标签隐藏正文，执行 callback 仍记录用量。

Todo 开启时使用官方 TodoListMiddleware；关闭时以 `middleware/todo.py` 的 DisabledTodoMiddleware 按相同名称替换该插槽，避免 Codex 等模型 profile 再次注入 write_todos。关闭实例没有工具或提示词，保留官方清单状态定义并在每次执行开始清空旧清单；同一任务 ID 或审批恢复也不保留停用的清单。主／子 Agent 都通过同一组装入口执行此规则。普通聊天启用 Todo 时由任务预算中间件只在新用户消息清理清单，审批恢复保留进度。

普通聊天的 `TaskBudgetMiddleware` 在新用户消息进入图时清零官方 thread 计数（含全局 `__all__` 与各单工具键）和旧 Todo；状态是 private，父子不复制。业务上下文 `user_message_id` 是任务边界，审批恢复沿用该 ID，独立图调用使用 HumanMessage ID。全局限额采用 error 行为，超额并行工具批次在工具执行前整体拒绝；执行保存 failed，错误码 `agent_call_limit_exceeded`。在此之下，对高频/易循环工具（`internet_search`、`web_fetch`、`eval` 以及主 Agent 的 `task`）叠加官方 `ToolCallLimitMiddleware(tool_name=..., thread_limit=..., exit_behavior="continue")` 单工具软限额（配置为 `0` 时禁用）：仅拒绝超限工具调用并返回错误 `ToolMessage`，不中断整轮执行，让模型基于已有信息顺滑收尾；被软拒的尝试仍计入全局 5000 硬上限（与 HITL 拒绝口径一致，防止模型反复无视拒绝提示死循环）；`eval` 内部触发的只读 PTC 仍受 `INTERPRETER_MAX_PTC_CALLS` 独立预算约束；无人值守分支移除全局模型/工具硬限流器（改由共享 `TaskRunControl` 控制总预算与错误码），但保留按单工具配置的软限额。不同子 Agent 分别计数，**不是整个任务跨所有 Agent 的全局金额或请求次数上限**。模型限额不把摘要、工具选择和失败重试当成功模型步骤；重试另有有限预算，用量账本记录每次真实模型尝试。

工具结果在返回提交到 Checkpoint 之前及 v3 `tools` 事件流发出前，由 `core/tool_redaction.py` 的 `ToolResultRedactionMiddleware`（复用 `langchain.agents.middleware` 的 `PIIMatch` 与 `apply_strategy(..., "redact")`）统一脱敏（受 `MELONCLAW_AGENT_TOOL_RESULT_PII_REDACTION_ENABLED` 控制，默认开启）。之所以放在 `wrap_tool_call` + 仅作用于 `tools` 通道的 `StreamTransformer` 而非直接挂载官方 `PIIMiddleware`：一方面避免未脱敏工具原文先写入历史 Checkpoint 快照或大结果落盘文件，另一方面规避 `langchain==1.5.2` `PIIMiddleware` 的 `_PIIStreamTransformer` 按固定 lookback 缓冲 AI 正文/推理增量的问题。检测器覆盖常见 API Token 前缀、密钥/Authorization 赋值、含密 URL 凭据段、URL token 参数、PEM 私钥以及当前 `Settings` 中的已知应用密钥；合法 JSON 走结构化递归脱敏，不改写数值/布尔与非凭据元字段（如 `password_min_length`、`secret_count`、`has_password`、`password_expired_at`），并跳过已脱敏预览（`****`、`<redacted>`、`[REDACTED...]`、`${VAR}`）及普通 URL/金融长编号；`output/formatting.py` 的 `sanitize_text` 同步复用其通用检测器，保证 SSE、前端预览与 Checkpoint 口径一致。

`ModelRetryMiddleware` 只重试网络/超时、429 和 500/502/503/504，使用指数退避与抖动；鉴权、参数、上下文超限、工具副作用不会重试。供应商 SDK 重试设为 0。`ProviderChatOpenAI` 标记任何已输出的正文、推理或工具参数片段，后续中断不重试，避免拼接重复回答。`ContextOverflowError` 在未输出时原样传给官方摘要兜底。内部摘要与选择器直接调用模型，不经过主模型重试 middleware，也没有 SDK 隐性重试。

工具执行链路在外层挂 `ToolErrorMiddleware`、内层挂 `ToolRetryMiddleware`（`on_failure="error"`）。`ToolRetryMiddleware` 仅对只读联网白名单工具（`internet_search`、`web_fetch`）的瞬时网络/超时/429/5xx 错误做指数退避重试，绝不自动重试有副作用的写入、Shell 或第三方 MCP 工具。重试耗尽或遇到可恢复的工具执行异常时，由外层 `ToolErrorMiddleware` 转为脱敏的错误 `ToolMessage` 交回模型降级处理（不暴露宿主机路径、凭据或原始堆栈）；控制流信号（HITL/`ask_user` 中断）、限额异常（`ToolCallLimitExceededError`）和后台硬停止异常（`TaskExecutionError`）始终原样放行。

`UsageObservationMiddleware` 在模型请求包装链内侧估算当前出站上下文（system、messages、可见工具 schema），发送 `context_usage`。摘要触发沿用官方 token counter 与历史消息策略，计数包含摘要插槽处的系统提示与可见工具；附件 hydration 和其他内层中间件仍可能补充请求内容，所以显示估算会与触发计数不同，不能视作精确剩余容量。附件图片/文件估算也不能代替供应商实际计费。

`output/events.py` 为每次执行创建独立 `core/model_usage.py` callback，继承到 selector、summary 与子图。发出 `model_usage`，包含调用 ID、用途、数据库模型 ID、状态、输入/输出 tokens、供应商报告的缓存读取 tokens；不保存提示词、模型响应、凭据或费用推测。失败尝试单独记录，供应商未报告时为 null；取消时未结束的记录保存为 unknown。

`ExecutionTrace` 按调用 ID 合并开始/结束，按作用域保留最后一个上下文估算。事件进入既有助手消息 `execution_snapshot.observations`，正常完成、失败、取消、审批暂停均走现有持久化收尾；审批恢复在旧账本上追加。Web 只在已结束的回复末尾显示一行已报告输入／输出合计，包含主模型、工具选择、摘要与子 Agent，按调用 ID 去重；完全未报告时不显示，部分上报标明“已报告”，真实零值保留。请求次数、分类明细和上下文估算保留在事件中，不进入聊天界面，也不产生空的执行展开区。历史载入继续复用相同事件。Todo 沿已有任务清单展示，不强制简单问答调用工具。

## 失败与安全边界

不新增工具副作用；`write_todos` 与 `compact_conversation` 只更新图状态或复用官方摘要 offload，不进入逐次审批，也不加入 PTC。write_file、edit_file、delete 在原路径与权限范围内免逐次审批；Skill 安装、MCP 测试和安装继续 HITL，Shell 与已授权外部 MCP 沿用免逐次审批边界。官方摘要历史 offload 是受控框架操作，沿既有 backend 记录历史，并不把用户工具写权限扩大。

输入很大、单条消息不可裁剪或估算低于服务端计数时，摘要仍可能无法满足窗口；最终错误会结束执行，不无限重试。摘要失败/历史 offload 失败沿官方行为处理，不能保证恢复所有媒体。当前 LocalShellBackend 仍不是安全沙箱。

## 运行与预期结果

调整运行参数后重启 Web 以重建缓存。本次装配变更无需更新数据库。

## 验证记录

离线真实图与 HTTP mock 覆盖审批恢复和新消息重置、超额并行批次不执行、瞬时错误重试、部分输出禁止重试、ContextOverflowError 保留、摘要隐藏与用量记录、真实官方选择器 token 上报、子 Agent 分组、历史去重与未知用量；前端验证账本归并与未报告语义。补充实际 `build_research_agent` 装配回归，覆盖主／子 Agent 隐藏大目录不摘要、可见大目录与长历史正常摘要，以及 Codex profile 下 Todo 启停、真实工具执行和同任务旧清单清理。`scripts/check.sh` 全部通过。真实供应商、PostgreSQL 和 MCP 的计费数据需运行环境验证；不宣称离线验证能确认这些外部行为。

`tests/test_middleware_behavior.py` 增加 13 个行为案例：真实 HITL 批准 / 拒绝与任务重置、模型额度耗尽后的审批恢复、业务消息 ID 优先级、429 / 503 恰好三次尝试与 401 一次失败、正文 / 推理 / 工具参数片段后中断不重试，以及应用组装入口的用量观测启停。普通问答在观测开启和关闭时都只有一次模型请求。

核实版本为 LangChain 1.5.2。官方 `after_model` 钩子倒序执行，HITL 暂停时待审批模型步骤尚未进入后续计数器，因此暂停快照可能比物理请求数少一个；恢复后补计，额度已耗尽时拒绝下一模型请求。官方 HITL 拒绝分支保留原 ToolCall 并添加 error ToolMessage，工具预算仍计入该请求，实际副作用为零。审批恢复测试同时核对预算与实际写入次数，避免把“拒绝执行”误判为“撤销调用预算”。

2026-10-04 由 `gpt-6-luna / xhigh` subagent 独立执行新 13 个案例和相关 34 个回归，各连续两次全部通过；主 Agent 的 `scripts/check.sh` 全量通过。案例矩阵、命令和审阅结论见 [行为验收记录](../exec-plans/completed/middleware-behavior-validation.md)。

参考：[官方 middleware](https://docs.langchain.com/oss/python/langchain/middleware/built-in)、[Deep Agents 上下文工程](https://docs.langchain.com/oss/python/deepagents/context-engineering)。已安装版本的实际 API 与默认组装作为实现依据。

## 工具名与混合批次

聊天、后台的主图与通用子图均安装 ToolNameGuardMiddleware。只对完整响应中的 tool_calls 与 invalid_tool_calls 检查名称。缺失、非字符串、空串或全空白名称触发 EmptyToolNameError，整个批次不能进入工具节点，已完成的先前操作不会回滚。异常不包含参数或路径。碎片流暂时缺名可以继续拼接。具名非法参数另走纠错或后台策略。

复验 tests/test_tool_name_guard.py 和 tests/test_agent_boundaries.py，检查正常与异常响应、碎片、同步异步及合法写入混批零调用。
