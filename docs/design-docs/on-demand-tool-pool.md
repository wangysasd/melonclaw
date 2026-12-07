# 按需官方工具选择与会话池

状态：已实现；核实版本：Deep Agents 0.7.5、LangChain 1.3.14。

## 背景与目标
每消息预选增加等待，用户希望采用官方选择算法，但仅在当前工具不足时调用。目标是普通聊天零选择调用、跨消息复用工具池，同时保持会话隔离与审批边界。

## 方案与关键取舍
官方 LLMToolSelectorMiddleware 负责结构化 schema、选名校验及数量限制。项目 ToolPoolMiddleware 负责生命周期，不维护第二套 JSON 选择解析器。find_tools 只提交需求或真实工具名称，不执行业务工具；下一次 before_model 以需求为 HumanMessage 委托官方公开 awrap_model_call，handler 只收集工具名。选择器不会每轮包住主模型。

应用工具在 `tool/tools.py` 装配时统一返回 LangChain `BaseTool`；内置 DeepSeek 联网搜索（`internet_search`）与网页读取（`web_fetch`）由 `tool/search.py` 的 `build_web_tools` 统一构造名称、描述和参数 schema，工具池与主/子 Agent 共用这些定义。选择器先于 Agent 图构建，必须在装配入口完成包装。直接传入普通函数会在读取 `.name` 时失败，连普通问答也无法开始；重新同步只读取会话状态，修复后需重启 Web 服务加载新代码。

池默认 16 个业务工具，每次最多选 8 个，每用户消息最多处理 4 个请求；同一模型轮次的并行请求合成一次选择。满时淘汰最早选择或使用的工具。基础/管理工具始终可见，不占池容量。参数从 core/config.py 进入，见 README；代码和 .env.example 提供默认值。

## 数据与事件流
用户任务 → 主模型使用当前 schema → 能力不足时 find_tools(query) → Command 追加带 turn_id/call_id 的请求 → before_model 选择 → Checkpoint 保存 pool 和 processed → 主模型使用扩充后的工具。选择阶段通过已有 custom 事件发出 selecting_tools、selection started/completed 与 waiting_model；官方内部调用在独立异步 config context 标记 TAG_NOSTREAM，内部结构化 JSON 不进入正文。

池跨用户消息保留；请求预算每消息重置，审批恢复使用相同用户消息 ID。目录摘要覆盖全部已授权工具名称、描述和 schema，变化清空池且不重放旧请求。主/子 Agent 都显式装配池，但 PrivateStateAttr 阻止请求/池状态在父子间复制或回写；共享 Agent 实例只持有不可变目录和配置。

工具可见性由 `ToolPoolMiddleware.filter_request` 统一解析。主／子 Agent 的官方摘要扩展在计数前复用该过滤，隐藏目录不占摘要预算；主模型继续使用同一规则，工具入池后其 schema 正常计入上下文。完整授权目录仍只用于按需选择，不因摘要过滤而删除工具或改变审批边界。

## 失败与安全边界
输入长度 1～512，拒绝空白需求。并行请求由 reducer 去重，在 before_model 统一截取预算；超出预算不进行选择。选择失败、超时或空结果不扩大可见工具；已处理请求不会自动重复，但 Agent 可以在预算内提交新的需求。供应商必须支持官方所用结构化输出，未支持时明确降级，不回退自定义 JSON 路由。取消传播，不写入凭据或异常原文。

find_tools 是内部状态请求，不执行外部工具、不改变授权，不进入审批清单或 PTC。选择工具只来自本次已授权目录；模型 schema 可见性不替代权限控制，MCP 启用状态与白名单、固定敏感工具 HITL 和文件边界继续执行；外部 MCP 调用免逐次审批。LocalShellBackend 仍非安全沙箱。无新增业务表，不维护旧 Checkpoint 字段兼容。

## 运行与验证
修改 .env 后重启现有 Web 服务，无需 db-init。配置模型后先发送简单问答，预计无“选择工具”；随后提出需要 MCP 能力的任务，缺工具时出现选择阶段；下一条使用相同工具的任务复用池。修改 MCP/Skill 所影响的工具目录后重新构建 Agent，池应失效。查看选择失败时的阶段与可见工具，不打印请求凭据。

自动验证覆盖无请求、官方真实 OpenAI-compatible JSON schema 请求、需求转交、跨消息/会话、审批恢复、目录变更、容量淘汰、并行预算、输入校验、超时、取消、v3 文本隔离和主/子图装配。实际供应商结构化输出、真实 PostgreSQL 与外部 MCP 需部署环境验证。

`tests/test_agent_tool_assembly.py` 通过实际 `build_research_agent` 入口装配应用工具，离线替换模型和 DeepSeek 搜索/读取传输，验证普通问答零选择、按需选择后执行内置搜索与网页读取、子 Agent 独立发现工具且父池不被覆盖，防止只测试已包装工具而漏检实际装配路径。

验证结果：`scripts/check.sh` 全部通过，覆盖后端编译、pytest、ruff、锁文件一致性、前端 lint/类型/测试与文档链接。真实 Deep Agents 父子调用已验证子池不继承或覆盖主池。

## 最终回执与精确加载（2026-10-28）

`find_tools(query=...)` 保留官方语义选择；`find_tools(tool_names=[...])` 使用目录中的完整名称精确加载，不调用选择模型。二者同时提供时以名称为准。query 最长 512 字符；名称最多 64 项、单项 1～128 字符，去重后匹配当前授权候选目录。未知名称整批拒绝，超过单池容量也整批拒绝，不猜测前缀或模糊回退。每消息预算与现有容量淘汰继续生效，多个并行请求以最终池为准报告剩余名称。

工具先提交请求并写入稳定 ID 的 queued ToolMessage；before_model 完成选择／校验后，以相同消息 ID 和 tool_call_id 替换最终回执，保留消息位置与工具调用协议。结果包含 status、added_tools、visible_tools（当前动态池，不包含常驻工具）和 hint。状态为 selected、no_match、degraded、unavailable、capacity_exceeded 或 exhausted；失败不泄露异常原文，取消继续传播。已处理请求不重复选择或追加回执。当前 degraded 统一表示选择失败或超时，尚未细分异常类型。

精确加载仍只改变当前已授权目录的可见性，不增加权限、不执行 MCP，不进 HITL 或 PTC，不新增数据库结构、配置项或依赖。更新后重启 Web 即可，无需 db-init／db-update。验收时先读 MCP 目录，再精确加载并实际调用；加载成功与远端执行成功分别判断。

验证：真实 Deep Agents 图覆盖语义／精确两条路径，同一条用户消息内收到最终回执并调用离线工具，精确加载零选择模型调用；同时覆盖无匹配、失败回执、未知名称整批拒绝、超容量、并行预算与跨消息池复用。真实外部 MCP 返回仍需部署环境验证。

本次验证结果：定向工具链 30 项通过，`scripts/check.sh` 全部通过（后端编译、全量测试、lint、锁文件及前端 lint／类型／测试、文档链接与空白检查）。

## Skill 关联工具按需披露（2026-12-06）

基于 `deepagents==0.7.44` 的 `SkillsMiddleware` `SkillToolResolver`（`metadata.include_tools` + `_tool_disclosure`），主 Agent、子 Agent 与无人值守分支统一将 `ToolPoolMiddleware` 置于 `StaticSkillsMiddleware` 之前，普通聊天主/子 Agent 均在 `StaticSkillsMiddleware` 之前挂载 `SkillFilterMiddleware`，并为 `StaticSkillsMiddleware` 注入 `middleware/skill_refresh.py` 的 `build_authorized_skill_tool_resolver`。

当模型通过 `read_file` 读取声明了 `metadata.include_tools`（空格分隔的精确工具名）的可见 `SKILL.md` 后，官方 `SkillsMiddleware` 在下一次模型调用自动经 resolver 披露对应工具，无需额外调用 `find_tools` 或触发选择器模型；支持 `mid_conversation_tools` 的模型走内联披露以保住前缀缓存，其余模型追加至工具列表末尾。摘要外层计数仍仅按 `ToolPoolMiddleware.filter_request` 估算（不提前放行 Skill 工具以避免干扰官方内联披露语义），实际出站工具 schema 由最内侧 `UsageObservationMiddleware` 统计，溢出仍由 `ContextOverflowError` 兜底。

安全边界：resolver 仅索引当前 Agent 已授权的 `BaseTool`（子 Agent 显式剔除 `configure_task` 与环境变量管理工具，无人值守分支与 `scope_allowed` 求交集），严格精确匹配，不猜测前缀、不扩大授权、不绕过 HITL 或 `TaskPolicyMiddleware`；主/子 Agent 被 `SkillFilterMiddleware` 排除的 Skill 不会触发披露，且 `_skill_tools_disclosed` 私有状态不向子 Agent 传播。
