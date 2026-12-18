# 质量评分与差距

最后核实于 2026-12-14。见[六阶段复验](exec-plans/completed/2026-12-13-phase6.md)和[技术债](exec-plans/tech-debt-tracker.md)。良表示本地机制有独立反例和可重复检查，中表示仍需人工验证或存在重要缺口，低表示缺少持续验证。评分范围仅限本仓库和本轮受控环境。

| 领域 | 评分 | 本轮证据 | 尚需验证 |
|---|---|---|---|
| 架构 | 良 | 13 包及根入口，真实文件和临时反例验证 core、agent、API 方向、包登记、900 行限制 | 动态导入、包内耦合和职责划分仍需评审 |
| 后端与恢复 | 良 | pytest 收集 1666，1663 通过，另 27 子用例通过。后台流七项通过，零 xfail。真实 JWT、ASGI SSE、图、PostgreSQL Checkpoint 和重复请求联测 | 3 项真实模型与 Langfuse 跳过，离线模型不代表供应商行为 |
| 数据与发布 | 中 | 专库 pgvector，历史起点、四表保全、拒绝写入竞争、备份恢复、重复升级、错配回滚均执行 | 真实目标、跨库复制、备份窗口、数据目录一致性和回切需单独演练 |
| 前端 | 中 | Vitest 70 文件 592 通过。Chromium 两种宽度、网络分块、回放及部分真实后端知识库流程 | 浏览器脚本为本轮探针，未纳入持续门禁。大分块、异步时序及音频残字节见 D6、D12、D23 |
| 文档 | 良 | 根入口、docs、ops 仓内链接、图片、标题锚点、知识地图和设计索引反例 | 检查针对仓内常用 Markdown 写法，无法判定外部 URL、渲染细节和文字事实 |
| 依赖与静态检查 | 良 | uv 锁定安装、npm ci、ruff E4/E7/E9/F/I、前端 eslint 和类型检查 | 额外 TRY/BLE 抽查 608 条，见 D3。未测行或分支覆盖率 |
| 自动化 | 低 | scripts/check.sh 提供本地门禁，生产构建单跑 | 仓内未提供自动 CI，未确认远端分支保护 |
| 可观测性 | 中 | 合成导出、失败隔离、日志脱敏及运行副本验证 | 本轮未验真实追踪平台、生产长时吞吐或强杀排空 |
| 安全 | 中 | 身份、租户与归属重验，资源审批、脱敏和审计回滚有反例 | JWT 保存在 localStorage，改密和登出不提前吊销。dev 切换、主机 Shell、文件扫描和生产评估边界仍需部署审查 |

## 证据入口

早期记录按当时版本解读。参见[治理基线](exec-plans/completed/2026-10-17-code-cleanup-audit.md)、[账户](exec-plans/completed/user-management-login.md)、[环境与缓存](exec-plans/completed/2026-10-18-environment-validation.md)、[任务可靠性](exec-plans/completed/2026-10-15-task-reliability.md)、[任务会话](exec-plans/completed/2026-10-15-task-conversation-refresh.md)与[历史云端验证](exec-plans/completed/langfuse-comprehensive-validation.md)。可复用步骤见[任务验收矩阵](design-docs/task-center-acceptance.md)和[数据库切换手册](database-cutover.md)。

## 环境陷阱（会误导判断）

1. **不要裸跑 `pytest` / `ruff`**。两者已声明为 dev 依赖，统一用 `uv run pytest` / `uv run ruff`；直接敲 `pytest` 可能命中 PATH 上其它项目的同名工具，产生假通过。
2. **服务启动既不建表也不升级**。`verify_schema` 只做校验；首次建库显式执行 `uv run melonclaw-db-init`，保留历史数据的结构变更显式执行 `uv run melonclaw-db-update`。
3. **不要从 stdin 直接调用 pytest.main 跑全套**。macOS multiprocessing spawn 需要可重载的入口文件；需要注入测试数据库环境时，通过子进程执行 `scripts/check.sh` 或 `uv run pytest`，不把环境凭据打印出来。
4. **lint 规则集写在 `pyproject.toml`**。不要在没有配置的情况下直接跑 `uvx ruff check`，不同 ruff 版本的默认集不同（0.16 的默认集包含 I / TRY / BLE）。
5. **前端全量测试保持最多 2 个 worker**。限制在 `frontend/vitest.config.ts`，避免组件并发渲染争抢资源造成短时限用例不稳定；检查命令不变，不用放宽超时掩盖失败。
6. **脚本成功不表示所有环境均已验证**。未安装前端依赖会跳过前端；未配置隔离数据库时，相应 pytest 用例也会跳过。交付须分别记录通过、失败、跳过和未运行，真实外部服务验收另列依赖与观察点。
7. **数据库复验先隔离**。从仓库根按[专库步骤](database-cutover.md#本机复演)载入变量并隔离进程，拒绝开发目标及回读真实配置。核对 pytest 的跳过来源。仅在有明确外部授权时另跑在线验证。
8. **构建单列**。完整检查后运行 npm --prefix frontend run build，同时看入口、按需包、浏览器请求和告警，不能用 dist 总大小推算首屏。
