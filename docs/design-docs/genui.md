# MelonClaw GenUI 实施设计（v3.0）

**目的**：定义聊天内生成式 UI（GenUI）的端到端架构与安全契约。在浏览器按需动态渲染受控界面，覆盖静态数据可视化、声明式多维筛选看板，以及支持显式提交发起追问对话的交互式表单。

基线依赖为 FastAPI、LangGraph、Deep Agents、Vite 5.4、React 18（`^18.3.1`）、Ant Design 6（`antd@^6.6.3`）、`@json-render/{core,directives,react}@0.24.0` 与 `zod@4.6.7`。既有背景与实施历史见[验收记录](../exec-plans/completed/2026-12-10-genui.md)、[收尾验收](../exec-plans/completed/2026-12-12-genui-final.md)、[架构](../ARCHITECTURE.md)、[按需工具池](on-demand-tool-pool.md)、[助手消息流](assistant-message-stream.md)、[执行准备与重放](execution-stream-performance.md)与[用户交互与审批](user-input-hitl.md)。

---

## 1. 总体目标与核心边界

### 1.1 架构与职责边界

1. **单一工具入口，自动派生交互模式**：仅向普通聊天主 Agent 按需开放单一工具 `render_ui`（注册于按需工具池，`description_key="genui"`）。工具顶层参数为 `title`、`root`、`elements`，可选 `state`、`submit`；`core/genui_catalog.py` 根据是否声明顶层 `submit` 或包含交互控件自动派生 `mode`（`"display"` 或 `"interactive"`）。
2. **闭集组件白名单与 Ant Design 6 原生实现**：仅开放 21 个可控组件，前后端共享同一份能力清单；前端使用 Ant Design 6 与 MelonClaw 设计 token（`14px` 正文、一致圆角与间距）直接实现全部 21 个组件，不引入 Tailwind、Radix 或 `@json-render/shadcn`。
3. **声明式通用 `dataset` 与安全通用 `submit`**：用声明式 `dataset` 统一驱动 `Chart`（`records`、`filters`、`group_by`、`group_order?`、`metrics`）和 `DataTable`（`records`、`filters`、`column_fields`）的浏览器端本地筛选与聚合；显式回传使用按钮 `on.press = {"action": "submit_action"}` 与顶层 `submit`（`action_id`、`button_id`、`fields`、可选 `label`），`action_id` 仅允许 `^[a-z][a-z0-9_]{0,31}$`（不能为 `submit_action` 或敏感字段名），拒绝敏感控件/路径名及 `repeat` 作用域内提交。
4. **独立持久化与专用流事件**：`chat_messages.ui_specs`（`JSONB NOT NULL DEFAULT '[]'::jsonb`，首次空库经 `uv run melonclaw-db-init` 创建，已有部署停服后经 `uv run melonclaw-db-update` 应用 `20261211_chat_message_ui_specs`）专责保存卡片配置与初始状态，与执行过程轨迹 `assistant_steps` 彻底解耦。流式传输使用独立的 `assistant_ui_spec` SSE 帧。
5. **与 HITL、PTC 和文件交付隔离**：`render_ui` 免逐次审批、不触发 `interrupt()`、不进入 PTC、不替代 `ask_user` 或 `core/hitl.py`；子 Agent 与后台定时任务默认排除。

### 1.2 工程与安全指标

- **首次普通聊天零 UI 开销**：普通问答首轮出站工具列表不包含 `render_ui` Schema；`vite build` 产物中，`GenUIBlock` 与 ECharts `ResultChartCanvas` 均为按需懒加载独立分包，不渲染 GenUI 卡片的聊天首屏零拉取。
- **全可达节点与动态预算校验**：`validate_ui_spec` 遍历 `root` 所有可达节点（包括 `visible: false` 隐藏分支），限制 `MAX_ELEMENTS = 80`、`MAX_TREE_DEPTH = 8`、`MAX_RENDERED_NODES = 200`、`MAX_CARD_BYTES = 96 KiB`、`MAX_TOTAL_CARDS_BYTES = 224 KiB`、`MAX_DIRECTIVE_STEPS = 128`、`MAX_DIRECTIVE_STRING_LEN = 10,000`，禁止嵌套 `repeat`，并在全静态节点与最坏展开路径上同步强制预算，防止通过隐藏分支或动态展开绕过校验。
- **Checkpoint 前强脱敏**：`core/genui_guard.py` 协同 `middleware/genui_budget.py` / `ToolResultRedactionMiddleware` 在模型响应写入 Checkpoint 前清洗含凭据、敏感字段、伪造内部标记、非法结构或超限载荷的 `render_ui` 参数（每轮模型调用只扫描一次，非 GenUI 消息零额外深拷贝）。
- **单回合预算控制**：`GenUIAttemptBudgetMiddleware` 控制单条用户消息最多 `MAX_ATTEMPTS_PER_USER_MESSAGE = 5` 次 `render_ui` 尝试与 `MAX_CARDS_PER_MESSAGE = 3` 张（总 `224 KiB`）卡片，同一 `tool_call_id` 复核内容指纹防冲突。

---

## 2. 模块组织与依赖合规

| 分层 | 关键模块 | 职责 |
|---|---|---|
| `database/` | `schema.py`、`updates/chat_message_ui_specs.py` | 为 `chat_messages` 定义 `ui_specs` JSONB 列并登记 `20261211_chat_message_ui_specs` 升级 |
| `core/` | `genui_catalog.py`、`genui_components.py`、`genui_directives.py`、`genui_budget.py`、`genui_guard.py`、`genui_text.py` | 21 组件白名单、`dataset` 与 `submit` 验证、深度/节点/指令/JSON 预算校验、表达式求值与替身校验、`ui_id` 确定性生成、Checkpoint 前安全清理、报告/标题文本提取 |
| `tool/` | `genui.py`、`tools.py` | 实现单一 `render_ui`（`content_and_artifact`），校验、预算控制与结果索引返回 |
| `middleware/` | `genui_budget.py`、`invalid_tool_call_recovery.py` | 主 Agent 单轮 `render_ui` 预算管理与按需前置清洗 |
| `output/` | `ui_specs.py`、`assistant_steps.py`、`events.py` | 从工具执行提取卡片与 `assistant_ui_spec` 事件；独立维持 `assistant_steps` 文本预算；`events_from_snapshot(id, steps, ui_specs)` 按权威卡片顺序回放 |
| `services/` | `genui_actions.py`、`result_index.py`、`execution.py`、`execution_finalize.py`、`chat.py`、`tracing.py` | `ui_action` 校验（带 `action_id`/`label`/`payload`）与新一轮对话构建；索引 `Chart.sources[].ref` 与 `Link.href`；持久化与 Langfuse 隐私脱敏 |
| `repository/` | `conversations.py`、`attachments.py`、`mappers.py`、`reports.py` | 读写 `chat_messages.ui_specs`；生成无重复标题的纯文本导出 |
| `frontend/` | `src/genui/{types,dataset,registry,GenUIBlock,anchors,genui.css}`、`src/components/{ChatView,ResultChartCanvas}.tsx`、`src/state/chatStream.ts`、`src/hooks/useChatStream.ts` | AntD 6 21 组件实现、`dataset` 本地计算、单实例 ECharts 更新、统一流式/完成渲染树、Store 跨锚点保持、历史与提交状态解耦 |

> 约束合规：`tool/` 与 `output/` 均只依赖 `core/`；`core/genui_*` 保持纯领域模块不依赖 `services/` 或 `repository/`；所有后端源码均在 `MAX_SOURCE_LINES = 900` 限制内。

---

## 3. 后端核心设计

### 3.1 `render_ui` 工具与 21 组件闭集

主 Agent 通过按需工具池发现并调用 `render_ui(title, root, elements, state?, submit?)`：
- **21 个允许组件**：
  - 布局（5）：`Card`、`Stack`、`Grid`、`Separator`、`Tabs`
  - 展示（7）：`Heading`、`Text`、`Badge`、`Alert`、`Chart`、`DataTable`、`Diff`
  - 动作与链接（2）：`Button`、`Link`
  - 交互表单（7）：`Input`、`Textarea`、`Select`、`Radio`、`Checkbox`、`Switch`、`Slider`
- 任何未注册组件、`dangerouslySetInnerHTML`、`class`/`className`/`style`/事件或未知键名均被 `validate_ui_spec` 直接拒绝。

### 3.2 通用 `dataset` 与安全 `submit`

1. **通用 `dataset`**（`core/genui_components.py` + `frontend/src/genui/dataset.ts`）：
   - `Chart.props.dataset`：`{ records, filters, group_by, group_order?, metrics }`，其中每条 `filter` 为 `{ field, state_path, all_value? }`（按标量等价匹配，默认 `all_value="all"`，不提供任意操作符），每条 `metric` 为 `{ field, series, agg }`（支持 `sum`/`count`/`avg`/`min`/`max`）。
   - `DataTable.props.dataset`：`{ records, filters, column_fields }`。
   - **必填与全量核验**：`Chart.props.rows` 与 `DataTable.props.rows` 仍为必填（作为降级和初始校验基准），后端不仅核验初始快照与 `dataset` 计算结果严格一致（包括 `bool` vs `int` 严格区分、half-up 舍入、Unicode 码点排序），还会检查 Chart 的每条记录（含当前未命中的记录）都有合法分组值。引用字段须存在于记录键的并集中，单条记录缺少的单元格按空值处理；前端使用一致算法在浏览器端即时筛选聚合，零网络请求。
2. **安全 `submit` 动作**：
   - `Button` 通过 `on.press` 声明 `{"action": "submit_action"}`（局部动作另支持 `validateForm`/`setState`/`pushState`/`removeState`），顶层提供 `submit = { action_id, button_id, fields, label? }`。
   - `action_id` 必须匹配 `^[a-z][a-z0-9_]{0,31}$`，且不能为 `submit_action` 或命中 `is_secret_field_name`；`label` 缺省时仅接受对应 `Button.props.label` 为静态非空文本（若按钮使用动态指令则必须显式提供 `submit.label`）。
   - `submit` 按钮及其引用的字段均不可放在 `repeat` 作用域内部，字段名、`props.name` 与 `$bindState` 路径段均须通过 `is_secret_field_name` 安全检查。

### 3.3 `validate_ui_spec` 与 Checkpoint 前防护

- **单一入口校验**：`validate_ui_spec` 检查参数总大小 `MAX_ARGS_BYTES = 128 KiB`、容器深度 `MAX_CONTAINER_DEPTH = 24`，对 `elements` 执行图可达性与无环/无孤立元素核验，并在 `_validate_element_static`、`walk_budget` 与 `walk_rendered` 中分别保证静态结构合规与最坏展开节点数 `<= 200`。
- **本地计费**：Radio/Select 的选项、绑定初值保持字符串。用 `{"$lookup":{"$state":"/plan"},"map":{"basic":100,"pro":200}}` 映射到数值（1–100 项），或用 `{"$toNumber":{"$state":"/price"}}` 转换数值或带可选正负号的十进制数字字符串（绝对值不超过 2^53−1，不接受空白、指数和单位）。直接引用选项时预检全部选项。开关使用 `{"$cond":{"$state":"/backup","eq":true},"$then":20,"$else":0}`，条件沿用 visible，两分支须同为数字、字符串或布尔值，均校验并计入预算。浏览器用原生条件和 `calculations.ts` 本地求值，非法转换或缺失映射触发卡片错误边界，不能按零报价。提交仍只引用控件，计算结果不作为可信成交价格。
- **表达式与循环（`repeat`）支持**：支持 `$state`、`$item`、`$index`、`$format`、`$math`、`$cond`、`$lookup`、`$toNumber`、`$concat`、`$count`、`$truncate`、`$pluralize`、`$join` 以及结构化 `visible` 条件（布尔值、字段比较或 `$and`/`$or` 组合）；禁止嵌套 `repeat`，按最坏展开次数累计整卡表达式与可见条件求值步数（最多 128），单次指令字符串上限 10,000 字符。禁止在 `repeat` 中提交。可追加的本地数组最多 20 项，浏览器拒绝超限追加并保留原状态；其他已有数组仍可缩短。
- **内部拒绝标记信任边界**：`validate_bounded_json` 拒绝原始模型输入中携带系统保留键 `GENUI_REJECTED_MARKER`；`core/genui_guard.py` 仅放行结构与错误码严格匹配的受控拒绝标记，防止通过标准调用、`invalid_tool_calls` 或供应商副本伪造绕过。

---

## 4. 独立存储、SSE 流事件与预算体系

### 4.1 数据库持久化与升级

- `chat_messages` 表新增 `ui_specs` 列（`JSONB NOT NULL DEFAULT '[]'::jsonb`），空库由 `melonclaw-db-init` 随 `schema.py` 创建，已有数据库由 `20261211_chat_message_ui_specs`（`ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS ui_specs JSONB NOT NULL DEFAULT '[]'::jsonb`）在停服后执行 `uv run melonclaw-db-update` 原子升级。
- **零混合结构**：`assistant_steps` 仅记录文本/思考/工具调用状态，不再内嵌完整 `ui_spec`；`enforce_assistant_steps_text_budget` 专注维持 `512 KiB` 执行轨迹文本预算，并在极端裁剪时至少保留一条 `SOURCE_TOOLS` 知识库引用记录。

### 4.2 流式事件与回放一致性

- `output/ui_specs.py` 提取 `ToolMessage` 中已校验的卡片并通过独立的 `assistant_ui_spec` 事件下发给前端，`execution.py` 收集 `ui_specs` 并在完成事务随 `chat_messages.ui_specs` 与 `completed` 快照一并提交。
- `output/events.py` 的 `events_from_snapshot(id, steps, ui_specs)` 在重放步骤后按已保存 `ui_specs` 数组的权威顺序发射 `assistant_ui_spec`，保证并行工具乱序完成时流式、重放、历史加载顺序完全一致。

### 4.3 `ui_action` 服务端校验与幂等重放

- `POST /api/conversations/{conversation_id}/messages` 支持可选 `ui_action` 字段：`{ source_assistant_message_id, ui_id, action_id, payload }`。
- `services/genui_actions.py` 在会话锁内复核来源消息属于当前用户与会话、状态为 `completed` 且为最新已完成回复、存在匹配 `ui_id`、`action_id` 与字段定义且安全校验通过；真实用户气泡保存带动作名称与字段值的可读摘要，传给模型的 `agent_input` 结构化携带 `action_id`、动作 `label` 与 `payload`，并保留原 `user_content` 以支持幂等重放。
- 4xx 客户端校验失败不设置发送队列 `blocked`，并继续排空队列中排队待发的普通消息。

---

## 5. 前端 Ant Design 6 实现与交互细节

### 5.1 Ant Design 6 闭集组件与单一 ECharts 实例

- **组件映射（`src/genui/registry.tsx`）**：21 个组件全部使用 `antd@^6.6.3` 与既有结果组件（`ResultTable`、`ResultChartCanvas`、`TextDiff`、`ResultSources`、`MarkdownLink`），统一由 `genui.css` 与 `theme/tokens.ts` 控制外观；表单控件统一支持绑定（`$bindState`）与未绑定本地可编辑初值、`blur` 校验与唯一 `useId()`/`aria-labelledby`（含 `Slider` 滑块手柄的无障碍标签关联）。
- **ECharts 单实例复用**：`ResultChartCanvas.tsx` 仅初始化一次 `echarts.init(...)`，筛选变化时调用 `chart.setOption(option, true)` 原地重绘并在卸载时清理；图表折叠明细表明确提示「查看筛选后的明细」/「查看绘图数据」。
- **运行时展开保护**：`GenUIBlock.tsx` 在每次状态更新后估算展开节点数，若超过 `200` 则原地降级为安全提示而不崩溃页面。

### 5.2 流式与完成态统一渲染树及锚点切分

- `ChatView.tsx` 对流式进行中与已完成消息复用同一 `anchors.ts` 内联分割渲染管线，锚点语法为正文独占一行 `{{ui:<ui_id>}}`（跳过围栏代码块与行内反引号示例代码）。
- 无显式锚点时，非交互展示卡置顶渲染，含交互控件或提交动作的交互卡置底渲染；`copyGenUI` 复制消息时把已识别锚点替换为卡片标题，保留完整正文与换行。
- `MessageBubble` 按 `ui_id` 维持持久的卡片 `StateStore`（通过纯类型引用的 `cardStoresRef` 传入按需加载的 `GenUIBlock`，不破坏主包懒加载分包），流式卡片进入正文锚点或态别切换后仍保留用户已选筛选条件。

### 5.3 历史探索与提交解耦

- 历史已完成消息中的 `Tabs`、`Select`、`Radio`、`Checkbox`、`Switch`、`Slider` 始终保持本地可探索，方便随时查看不同切片数据；
- 只有最新一条已完成消息允许触发向服务端提交 `submit_action`；提交进入 `pendingRetry` 时仅禁用新动作提交，`重试提交` 按钮与活跃运行状态解耦（即使发送队列处于 `blocked` 仍可重试同请求），历史探索也不因等待重试而被误锁死。

---

## 6. 链接引用、附件边界与可观测性

### 6.4 浮层、链接与可观测性

- **结果索引打通**：`services/result_index.py` 一并索引 `ui_specs` 中 `Chart.sources[].ref` 与 `Link.href` 引用的 `/outputs/` 成果文件与附件，路径校验与 `storage/results.py` 保持一致（拒绝 URL 解码后的隐藏目录、遍历段与非法控制字符）。
- **知识库引用约束**：`Link` 组件复用 `KnowledgeCitationProvider` 白名单校验，未命中当前助手来源白名单的内部知识库链接退化为纯文本标签。
- **Langfuse 隐私脱敏与故障诊断**：`trace_chat_execution` 在 `ui_action` 回合传入结构化 `{"ui_action": True}` 作为追踪根输入而非用户表单摘要；`core/trace_callbacks.py` 与 `core/trace_privacy.py` 移除卡片源码、参数与表单内容，仅保留卡片字节数（`card_bytes`）、状态与标准化拒绝码。

---

## 7. 销售图验收样例

> 以下场景是核心多控件回归基线，用以验证单一 `render_ui`、通用 `dataset`、安全 `submit`、历史探索解耦与锚点排版。

### 7.1 一期从工具调用到历史重放

1. **按需发现**：首次简单问答工具列表不含 `render_ui`；请求展示图表、表格或 Diff 后，主 Agent 通过 `find_tools` 加载 `render_ui` 并生成合法配置。
2. **校验与流式展现**：`validate_ui_spec` 校验全部 21 种组件、深度、节点数与链接安全性，通过 `assistant_ui_spec` 下发并渲染；无锚点展示卡位于正文上方，折叠明细表支持 TSV 复制与 CSV 导出。
3. **落库与历史重载**：完成回复把卡片快照独立写入 `chat_messages.ui_specs`；刷新页面或切换会话后从同一字段恢复，`Diff`、`Chart` 与 `{{ui:<ui_id>}}` 锚点位置、标题无重复。

### 7.2 二期在原图上筛选与续聊

1. **通用 `dataset` 本地筛选**：卡片通过 `Tabs` 切换「趋势图」与「明细数据」，顶部 `Select`（如「地区」「季度」）绑定状态路径；选中「华东」「第三季度」后，`Chart` 实时聚合为 `["Q3", 145, 12]`、`DataTable` 实时筛选保留两行明细，期间零网络请求。
2. **显式安全提交与保留选择**：点击绑定 `on.press = {"action": "submit_action"}` 且顶层配置 `submit = {"action_id": "deep_analyze", "button_id": "...", "label": "深入分析", "fields": {...}}` 的按钮后，请求携带 `ui_action` 创建真实用户气泡（摘要含动作名称与筛选条件），向模型传递含 `action_id`、`label` 与 `payload` 的结构化输入，同时保留原卡当前下拉选项不重置。
3. **历史探索解耦**：新一轮回复完成后，回看上一条销售看板卡片，依然可切换「地区/季度」和 `Tabs` 本地查看其它数据切片，而旧卡的服务端提交按钮保持禁用锁定。
