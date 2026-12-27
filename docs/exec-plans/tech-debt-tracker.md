# 技术债清单

只记录**已知且尚未解决**的问题。解决后移到「已偿还」，保留一行用于追溯。

2026-12-14 核对见[六阶段复验](completed/2026-12-13-phase6.md)。历史外部验证沿用原日期，不据此推定当前生产状态。

## 待处理

| 编号 | 问题 | 影响 | 建议动作 | 依据 |
|---|---|---|---|---|
| DB-TEST | 专用测试库用例已移除 | 常规检查无法验证数据库升级、并发约束和事务回滚 | 涉及这些行为的发布在独立环境复演 | [切换与回退](../database-cutover.md) |
| D3 | TRY/BLE 未启用 | 额外执行 `uv run ruff check --select TRY,BLE src tests --statistics`，TRY003 440、BLE001 70、TRY301 65、TRY300 16、TRY004 16、TRY203 1，共 608 条。2026-10-17 基线 435，范围和版本可能不同 | 先核对异常边界、脱敏和取消传播，再按模块处理 | pyproject.toml |
| D5 | 构建产物 `__pycache__`、依赖目录与源码混在树里 | 检索噪声大，容易误读文件规模 | 依赖 `.gitignore` 已覆盖，检索时注意排除 | 仓库结构 |
| D6 | 会话编排仍较集中 | 事件、气泡、附件轮询与模型表单已经拆分，队列、恢复和会话命令仍有较多关联状态 | 下一步优先验证队列、草稿与异步取消的时序再提取 | [Phase 5](completed/2026-12-13-phase5.md) |
| D7 | 无本地可观测性栈 | agent 无法自行验证启动耗时、事件延迟等指标 | 需要时再加最小实现，不要提前建设 | `docs/QUALITY_SCORE.md` |
| D9 | 仓库不再提供自动 CI，分支保护状态待核实 | 推送和 PR 不再自动执行检查；若分支保护仍要求旧检查，可能阻止合并 | 提交前运行 `scripts/check.sh`，并核实分支保护配置 | `scripts/check.sh` |
| D10 | Shell 沿用受信任本地开发免审批例外 | `execute` 未登记在当前审批清单；`LocalShellBackend` 不是沙箱，误操作/提示注入可直达宿主机 | 先设计隔离与授权边界，再评估 `core/hitl.py` 的 `TODO(sandbox)`；旧注释配置本体已删除，不能靠取消注释恢复 | `src/melonclaw/core/hitl.py`、`docs/ARCHITECTURE.md` 第 5.1 节 |
| D11 | 长会话流持续占用业务数据库连接 | 同时执行数接近连接池上限时，普通业务查询会等待 | 短事务复演不能证明长流容量。下一步在连接池逼近上限时测等待和锁持有时间；确认负载后优先评估独立限额锁池，再设计可保护 Checkpoint 的租约方案 | `repository/locks.py`、`database/database.py` |
| D12 | 按需分块仍较大 | 入口 768148 B、工作区 JS 535150 B，dist 增加 16907 B，静态请求数增加。PDF worker 仅首次检查时获取 | 用不同缓存和网络条件验证首屏时延及分块代价 | [三轮采样](completed/2026-12-13-phase5-network.md) |
| D14 | session.runStatus 没有独立业务读取，仍触发完整订阅 | 100 次交替更新中身份、目录、侧栏、外壳只渲染一次；完整订阅仍更新 101 次 | 先验证完整订阅不依赖这些刷新，再考虑移除写入和相关测试约定 | [Phase 5](completed/2026-12-13-phase5.md) |
| D15 | `load_mcp_tools` 只有测试调用 | 生产装配走 `build_mcp_tools`，会附带目录工具；公开函数另有空配置、取消传播和脱敏重抛，两套语义不同 | 确认没有仓库外导入后，再决定保留或迁移其失败语义。不要把它当成 `build_mcp_tools` 的空壳删掉 | `src/melonclaw/tool/tools.py`、`tests/test_mcp_tools.py` |
| D16 | 收起态工具摘要没有界面调用 | 仓外复用未排除。`summariseAgentTools` 只被 `agent-execution.test.tsx` 使用。执行区组件不调用它 | 先确认收起态不再展示工具名摘要，再删除函数和对应断言。在此之前保留计数规则 | `frontend/src/lib/agentRun.ts` |
| D18 | 手机号换绑和解绑尚未实现 | 当前支持注册、短信登录、首次绑号和手机验证码找回密码，但绑错号码尚无自助换绑或解绑入口 | 另行确认号码回收和人工处理，再设计换绑和解绑 | [短信注册与登录](../design-docs/sms-registration-login.md) |
| D21 | 复杂多控件 GenUI 看板的模型生成偶有校验重试 | 已将工具收敛为单一 `render_ui`，并用通用 `dataset` 与安全 `submit` 取代专用模板。已补充表达式和控件示例并[复测云成本卡](completed/2026-12-11-genui-browser-qa.md)。已增加[计费表达式和选项预检](completed/2026-12-12-genui-calculation.md)。同时生成大量输入控件与表达式时，模型仍可能触发 `validate_ui_spec` 纠错 | 结合 `assistant_ui_spec` 与追踪里的拒绝原因码观察首次出图率 | [复杂销售看板复验](completed/2026-12-11-genui-sales-dashboard.md) |
| D22 | 常驻管理工具与小目录直出增加首轮上下文 | 2026-12-13 离线全能力样本主聊天工具定义从 20,517 增至 45,422 字节。12 月 14 日复测与原结果一致。选库与 Skill 还可能额外展示授权工具，聊天摘要估算早于 Skill 披露 | 保留授权和常驻约定，用实际供应商统计核对 token、窗口余量和前缀缓存收益 | [工具目录](../design-docs/on-demand-tool-pool.md) |
| D23 | 朗读流在完整样本后留单字节仍报告完成 | `playPcmStream` 输入 [0, 64, 255]，播放一个样本并返回 done，可能掩盖尾部截断 | 区分正常跨块拼接与末块损坏，补零样本、截断、取消和用户提示反例后确定拒绝策略 | frontend/src/lib/readAloud.ts |

## 审计结束后的独立评估记录

2026-10-17 的未实施候选不是继续执行的授权。2026-11-18 重新核对后，已处理的项见[代码治理计划](completed/2026-11-18-code-governance.md)。下表只保留仍未处理的边界。

| 候选 ID | 当前记录 | 后续边界 |
|---|---|---|
| CLN-014 | 两种刷新 Hook 有重复循环，但业务语义不同 | 默认保持分离，不扩大普通会话正文轮询 |
| CLN-016、018 | 大模块职责与前端首屏分块 | 需要独立拆分方案或性能测量；同 D6/D12 |
| CLN-028、031 | `parseResultBlock` 与 `tasks.now` 已在 2026-11-18 收敛。`summariseAgentTools` 仍只被测试调用 | 见 D16；不要为了消除测试而删掉尚未确认退出的摘要规则 |
| CLN-019 | 直接依赖的外部 Skill 消费者未验证 | 不凭源码没有 import 删除依赖 |
| CLN-020、030 | 2026-12-12 移除四个无派发动作及模型选择的单向存储写入。保留运行和引导状态 | 见 D14。继续验证重渲染、断线恢复和跨会话时序 |
| CLN-021、027、029 | 2026-11-18 已删除 `AssistantStepProjector` 和未接入校验的 `resource_service.MCP_TRANSPORTS`。`load_mcp_tools` 仍保留 | 见 D15 |
| CLN-022 | 旧审批展示与恢复分支 | 历史 Checkpoint/快照消费者未排除，保留 |
| CLN-023、038 | 已移除旧品牌分支、GlassIcon 及专用样式 | 动态名称及外部静态 URL 未排除，保留公开文件 |
| CLN-026、032、034 | 2026-11-18 已去掉未使用的 `parent_scope` 和 `_require_provider_row` 的 `user_id`，账本复用已改走 `_is_open_ledger`。`build_custom_tools` 的 `settings` 现在读取 DeepSeek 凭据，不再是未读参数。聊天安装身份核验未改 | 本轮复跑 MCP 并发确认和环境批量事务，未覆盖外部服务竞争；不要合并安装身份校验 |
| CLN-033 | 密码命令的第二次环境加载 | 可能改变配置来源，不能直接视作等价重复 |
| CLN-037 | 未挂载的页脚声明组件 | 2026-11-26 已移除访问确认弹窗。ComplianceStatement 仍未挂载，去留尚未决定 |

## 已偿还

- D2 · 2026-12-14 `test_jwt_question_sse_resume_and_replay` 联通真实 JWT、ASGI、SSE 编码、离线模型真实图、专库 Checkpoint 和历史。非法回答 422，原卡保留，重复决定只返回回执，重复消息回放已保存快照。外部模型和代理断网另验。

- D13 · 2026-12-13 [Phase 4](completed/2026-12-13-phase4.md) 显式管理生产者与订阅清理，首次迭代前关闭和异常回收已移除 strict xfail。见 `test_review_background_stream.py` 与 `test_phase4_concurrency.py` 的 ASGI 断线屏障。12 月 14 日七项后台流及双 ASGI 分支复跑通过。

- D17 · 2026-12-13 以 e11c1be、b1c9e6f、d1379e0 三份历史 DDL 在非 public schema 验证解析引用未建、已建、冲突回滚和重复升级。12 月 14 日在专库重跑通过，旧登记未改，见[切换手册](../database-cutover.md)。

- KB3 / D19 · 2026-12-12 修复[隔离 PostgreSQL 复验](completed/2026-12-12-genui-final.md)发现的上下文查询错误。`knowledge_context_chunks` 通过分块所属版本关联并核对文档。22 项知识库 PostgreSQL 测试通过，覆盖历史版本读取、文档与版本错配、无权限访问。D19 为 11 月 26 日同一问题，旧查询误用 knowledge_chunks.document_id。12 月 14 日核对 repository/knowledge_search.py 的 knowledge_context_chunks 通过 r.document_id 关联，test_knowledge_search_postgres.py 五项实跑通过，未重复改 SQL。

- D20 · 2026-12-11 完成 GenUI 的保存故障、审批与追问恢复和 21 个开放组件的 Chromium 回归。[验收记录](completed/2026-12-10-genui.md)

2026-10-17 文档整理：D8 的附件草稿已合并至现行附件设计和架构能力边界；OCR/对象存储等未实现扩展及旧框架行号不保留为当前功能说明。

| 日期 | 问题 | 处理方式 |
|---|---|---|
| 2026-11-18 | 旧投影别名、未接入的 MCP 传输常量、重复时钟和账本判断、HTTP 层拼装知识库详情、聊天/会话归约与副作用混在同一文件 | 见[代码治理计划](completed/2026-11-18-code-governance.md)。未改数据库，未删除仍有独立语义的公开 MCP loader |
| 2026-09-13 | `AGENTS.md` 只有规则、没有知识地图，且“提交前运行检查”没有可执行命令 | 新增知识地图与依赖方向章节，检查命令落到 `scripts/check.sh` |
| 2026-09-13 | README 混入 UI 实现细节 | 迁移到 `docs/FRONTEND.md` |
| 2026-09-13 | D1 没有 CI | 新增 `.github/workflows/check.yml`，与 `scripts/check.sh` 覆盖相同范围 |
| 2026-09-13 | 后端 lint 无配置，结果随 ruff 版本漂移 | `pyproject.toml` 增加显式 `[tool.ruff]`，钉住规则集与目标版本 |
| 2026-09-13 | D4 `pytest` 未声明为项目依赖 | 在 `[dependency-groups] dev` 中声明 `pytest`、`ruff`；`check.sh` 与 CI 统一改用 `uv run` |
| 2026-09-13 | D3 的导入顺序部分（23×I001） | `uv run ruff check --fix --select I` 整理 23 个文件，并把 `I` 纳入强制规则集 |
| 2026-11-07 | KB1 导入发布前 Path.open 参数错误 | 改用支持opener的内置open，保留UTF-8/0600；完整Processor回归及真实各格式发布/下载/替换复验通过，见[导入验收](completed/knowledge-ingestion-acceptance.md) |
| 2026-11-07 | KB2 parser 旧绑定断言不符合固定OCR契约 | 校正新库空解析引用断言，保留固定模型/供应商绑定与ACL检查；独立PostgreSQL全知识库85项通过 |
