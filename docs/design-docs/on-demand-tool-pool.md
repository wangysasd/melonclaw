# 授权工具目录与按需选择

当前依据为 Deep Agents 0.7.44、LangChain 1.5.2 和仓库装配测试。配置见[工具池参数](../configuration.md#工具池)，角色见[运行控制](agent-runtime-controls.md)。

## 先授权，再决定展示

`agent/chat.py`、`agent/task.py` 只使用服务端提供的能力。MCP 先按当前身份、来源、启用状态和白名单装配，后台再与任务许可求交集。`agent/directory.py` 为每个角色单独应用排除项、按最终工具名去重。重复引用同一工具只算一次，空名、保留的发现工具名和冲突定义拒绝装配。单个 MCP 服务返回同名的冲突授权定义时隔离该服务，不能让后一个实现覆盖前一个。

| 类别 | 计数与可见性 |
|---|---|
| 框架、文件、TODO、委派、压缩、用户输入、Memory、解释器 | 由各角色中间件和能力开关提供，不计入 N |
| `internet_search`、`web_fetch`、`list_mcp_tools`、任务历史与完成 | 角色具备时固定展示，不计入 N。目录工具只报告 MCP，外部 MCP 工具另计 |
| Skill、MCP、Env 管理与 `configure_task` | 已授权角色常驻，不计入 N。草稿只提供本轮上下文。Env 仅普通主图，任务配置还要求非项目、当前真实用户消息和该消息内先 inspect 再按版本 save |
| 已授权外部 MCP、知识库工具、普通主图的 `render_ui` 等业务工具 | 按名计入 N。选库、读取 Skill 或已入池均不改变 N |
| `find_tools` | 仅大目录追加，不计入 N |

以 `settings.tool_pool_size` 为 T，默认 16。N ≤ T 时直接绑定全部授权工具，不注册 `find_tools`，不创建选择器，不提示发现，不发送选择事件。N > T 时仅动态池受 T 限制。模型先看到常驻工具和已入池工具，本轮明确选库再显示授权的知识库工具。读取可见 Skill 后还能额外披露候选工具，按名称去重，均不抢占池位。总可见数可能超过 T。更大的常驻目录会增加出站 schema 开销。

展示与执行分开。完整授权工具仍注册到工具节点，隐藏的已授权候选可能按真实名称直接调用。未知或已撤权工具没有可用实现。后台 TaskPolicy 还在响应提交和工具执行时验证白名单，子图不能再委派或完成任务。聊天中已授权的文件写入与既有 MCP 调用免逐次审批，仍执行路径限制。安装 Skill、测试或安装 MCP、确认 Env 变更保留相应 HITL。发现、管理及外部 MCP 不进入 PTC。

## 大目录的请求与回执

1. 模型可用 `find_tools(tool_names=[...])` 精确加载，或用 `query` 描述需求。两者同时提供时名称优先。名称最多 64 项，每项 1～128 字符，未知名称或单次超容量整批拒绝。需求去空白后非空，最多 512 字符。工具只提交请求，不执行业务操作。
2. `tool/tool_discovery.py` 发出带业务消息 ID 和调用 ID 的请求及稳定 ID 的 queued 回执。`middleware/tool_selection.py` 在 before_model 合并同批语义请求，委托官方 LLMToolSelectorMiddleware 选择，handler 只收集候选名。无请求和精确加载均零次选择调用。默认单次最多选 8 个，每条聊天消息最多处理 4 个请求。后台主子共用发现额度，内部选择也扣模型预算。
3. 语义选择沿用 selecting_tools、selection started/completed 和 waiting_model，内部调用标记 TAG_NOSTREAM，结构化输出不进入正文。超时默认 10 秒，失败保留原池且不输出异常原文，取消继续传播。
4. 用相同消息 ID 和 tool_call_id 原位替换回执。status 为 selected、no_match、degraded、unavailable、capacity_exceeded 或 exhausted。added_tools 和 visible_tools 按最终动态池报告，hint 说明后续操作。按最近选择或使用顺序保留，超限淘汰最早项。
5. 池和请求存于 Checkpoint 私有状态，父子与会话隔离。新消息复用池、重置请求预算，审批恢复沿用原业务消息。指纹包含场景、层级、模式、容量和排序后的候选名、描述及参数。大目录变化时清池，当前消息旧请求标为已处理。切至直出由 DirectToolsMiddleware 清除旧池和请求，两种切换都把失效的排队回执改为 unavailable。切回原目录不会重放旧请求。

## Skill 披露和上下文

聊天主子图在 StaticSkillsMiddleware 前过滤本轮可见 Skill。读取 `SKILL.md` 后，官方 SkillsMiddleware 按 `metadata.include_tools` 的空格分隔精确名称请求 resolver。它只索引当前角色已授权的业务候选。已可见项不重复加入，过滤掉的 Skill 不触发披露。支持 mid_conversation_tools 的模型可以内联披露，其他模型追加 schema。披露不调用选择模型，不传播父子私有状态，也不能恢复撤权工具。

聊天摘要按当前池和选库预估，官方 Skill 披露发生在摘要之后。最终出站上下文由启用的 UsageObservationMiddleware 估算，包含披露后的消息和工具。后台 TaskContextLimitMiddleware 在披露、历史注入及上下文编辑之后检查上限。估算与供应商实际计费可能不同。

## 验证

`test_agent_directory.py` 覆盖阈值、混合角色、伪造发现和真实 PostgreSQL Checkpoint 跨阈值切换。`test_tool_selection_lifecycle.py` 覆盖语义合并、精确加载、超时、最终回执、恢复与淘汰。`test_skill_refresh.py`、`test_agent_tool_assembly.py` 和 `test_task_resources.py` 通过实际主子图验证过滤、执行、计数与审批。真实供应商和远端 MCP 可用性需单独验证。
