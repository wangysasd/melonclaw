# 官方中间件三项增强：单工具软限额、工具结果凭据脱敏、Skill 关联工具按需披露

状态：已完成
开始日期：2026-12-06
完成日期：2026-12-06

## 目标

基于已锁定的 `langchain==1.5.2` 与 `deepagents==0.7.44` 原生能力，在不破坏现有多租户/权限/前缀缓存契约的前提下，引入三项官方中间件增强：单工具软限额、工具结果入模前凭据脱敏、以及读取 Skill 后自动披露已授权关联工具，并通过全量离线测试与 `scripts/check.sh`。

## 背景

- 运行控制现状见 [Agent 运行控制与用量](../../design-docs/agent-runtime-controls.md) 与 [按需官方工具选择与会话池](../../design-docs/on-demand-tool-pool.md)。
- 全局 `ToolCallLimitMiddleware(thread_limit=5000, exit_behavior="error")` 无法对单一高开销工具做温和降级；官方支持按 `tool_name` 叠加多个 `exit_behavior="continue"` 实例。
- 出站 SSE 与追踪已脱敏，但 `ToolMessage` 内容在发往外部 LLM 与落入 Checkpoint 前尚无统一凭据脱敏层；官方 `PIIMiddleware(apply_to_tool_results=True, strategy="redact")` 可在 `before_model` 统一兜底。
- `deepagents==0.7.44` 的 `SkillsMiddleware` 支持 `metadata.include_tools` 与 `SkillToolResolver`，读完 `SKILL.md` 后即可按需披露工具，减少 `find_tools` 往返。

## 步骤

- [x] 记录 `note/note.md` 与执行计划
- [x] 在 `core/config.py`、`.env.example`、`core/tool_redaction.py` 与 `core/agent_controls.py` 实现单工具软限额与 `PIIMiddleware` 工具结果凭据脱敏
- [x] 在 `middleware/skill_refresh.py`、`core/agent.py`、`core/task_agent.py` 接入 `StaticSkillsMiddleware` 的授权 `SkillToolResolver` 并对齐主/子/后台中间件顺序
- [x] 在 `tests/test_agent_controls.py`、`tests/test_skill_refresh.py` 补充真实图行为回归测试
- [x] 同步 `docs/ARCHITECTURE.md`、`docs/design-docs/agent-runtime-controls.md`、`docs/design-docs/on-demand-tool-pool.md`、`docs/design-docs/index.md`、`docs/configuration.md`，完成后将计划移入 `completed/`
- [x] 运行 `scripts/check.sh` 全量验证并记录结果

## 验收标准

- 单工具软限额：`internet_search` 等工具超过单工具上限时以 `exit_behavior="continue"` 返回错误 `ToolMessage` 且不执行该次工具，模型可继续收尾；审批恢复保留计数，新业务消息由 `TaskBudgetMiddleware` 重置；设为 `0` 时禁用。
- 工具结果凭据脱敏：开启时 `PIIMiddleware` 在入模前遮盖工具结果中的 API Key、Bearer/Basic、密钥赋值、含密 URL、URL token 参数、PEM 私钥与已知应用凭据，保持 JSON 合法，且不误伤正常 URL、金融数值与已脱敏预览（如 `****`、`<redacted>`、`${VAR}`）；关闭开关时不做改写。
- Skill 工具按需披露：读取含 `metadata.include_tools` 的 `SKILL.md` 后，仅当名称精确命中当前 Agent 授权目录（含子 Agent 排除表与无人值守 `scope_allowed`）时才披露工具并可执行，未授权名称静默忽略不扩权；被 `SkillFilterMiddleware` 排除的 Skill 不触发披露。
- `scripts/check.sh` 通过（无失败项），明确标注通过与因缺外部环境跳过的项。

## 决策日志

| 日期 | 决策 | 原因 |
|---|---|---|
| 2026-12-06 | `PIIMiddleware` 采用自定义 `"secret"` 检测器而非启用内置 `url`/`email`/`credit_card` | 避免破坏联网搜索/网页抓取的 URL 引用及金融长编号，精准覆盖凭据与已知应用密钥 |
| 2026-12-06 | 采用 `ToolResultRedactionMiddleware`（`wrap_tool_call` + 仅作用于 `tools` 通道的 `StreamTransformer`）并让 `output/formatting.py` 复用通用检测器 | 审查发现官方 `PIIMiddleware` 仅在 `before_model` 生效会导致工具原文先落入历史 Checkpoint，且清空其 `transformers` 后 v3 `tools` SSE 未覆盖新检测器；改为在 `wrap_tool_call` 提交前脱敏 + `tools` 专用流变换，同时增加 JSON 结构化脱敏与非凭据元字段排除，彻底消除历史 Checkpoint 与前端事件泄露风险且不缓冲 AI 正文流 |
| 2026-12-06 | 在 `core/agent.py` 的 `child_middleware` 补挂 `SkillFilterMiddleware()` | 避免通用子 Agent 绕过本轮显式 `selected_skills` 过滤并触发被排除 Skill 的 `include_tools` 披露 |
| 2026-12-06 | 主 Agent 将 `tool_selector` 移至 `SkillRefreshMiddleware` / `SkillFilterMiddleware` / `StaticSkillsMiddleware` 之前 | 与子 Agent 和无人值守分支顺序统一，使 `StaticSkillsMiddleware` 能在 `ToolPoolMiddleware` 过滤后再按需披露 `metadata.include_tools`，同时保持 `system_message` 拼接顺序与前缀缓存不变 |
| 2026-12-06 | `SkillToolResolver` 仅按精确工具名匹配当前 Agent 授权目录 | 保持“白名单交集、不猜测前缀/模糊回退”的安全不变式，并防止子 Agent 或后台任务越权访问受限工具 |

## 验证记录（2026-12-06）

- 定向测试：`uv run pytest -v tests/test_agent_controls.py tests/test_skill_refresh.py` — **26 passed**（覆盖单工具软限额温和降级与按消息重置、0 禁用与主/子范围边界、历史 Checkpoint 全快照与 v3 工具 SSE 事件脱敏、并行工具与 `Command` 返回脱敏、合法 JSON 与非凭据元字段保真、流式短正文及中断前增量不被缓冲、`build_research_agent` 与 `build_unattended_agent` 的 Skill `metadata.include_tools` 按需授权披露、子 Agent `SkillFilterMiddleware` 继承、以及 Skill 披露敏感工具的 HITL 审批与恢复）。
- 全量检查：`scripts/check.sh` — **全部通过**（`git diff --check`、`compileall`、`pytest` 含架构依赖与文档链接校验、`ruff`、`uv lock --check`、`eslint`、`tsc --noEmit`、`vitest`）。
- 未运行/环境依赖：真实 PostgreSQL、外部 LLM 供应商流式响应与第三方 MCP 连接未在本地运行；不将离线测试等同于真实外部环境验收。
