# 聊天执行投影与快照契约

## 生效边界

每次执行由 `services/execution.py` 创建一个 `output/execution_projection.py::ExecutionProjection`。同一实例管理步骤、计时、子 Agent 和用量。v3 各生产者在 `output/events.py` 上共用该实例的步骤累加器。根步骤由生产者归约一次，出队后只登记顺序和展示轨迹。外部增量重建走 `accept` 的未投影分支。幂等重放走 `services/execution_finalize.py::replay_event`。开始帧之后只发送提交快照和关闭帧，不从合并后的文本倒推原始增量。

普通聊天、审批和用户回答的 SSE 统一发送 `type=execution` 的信封。业务内容在 `payload` 中。`user_input_accepted`、传输错误、心跳与 `done` 属于传输层，独立处理。数字 SSE id 仅对一次 HTTP 响应有效，包含传输回执。业务 sequence 从每次尝试重新起算。断线通过 GET 历史恢复，无独立事件表、跨进程游标或逐帧写入。

## 字段字典

|字段|类型与定义|现行来源与消费|
|---|---|---|
|conversation_id / message_id|字符串，执行绑定的会话和助手消息|message_started 与历史 conversation.id、items[].id。request_id 标识消息对，user_message_id 标识用户消息|
|run_id|字符串，本次尝试标识|恢复时生成新值，继续原助手消息与历史步骤|
|sequence / event_id|从 1 连续递增的整数 / UUIDv5 字符串|URL 命名空间下按 melonclaw/会话/消息/运行/序号派生。同次尝试同序号稳定，重复文本可以有多个序号|
|step_id|字符串或空|step.id 或 step_id，对应 execution_snapshot.steps[].id。ordinal 排序，content_blocks 保留 reasoning 与 text 的先后|
|subagent_id / parent_subagent_id|字符串或空|v3 命名空间与父作用域。子事件保留在 execution_snapshot.observations，不能混入根答复|
|parent_call_id / call_id|字符串或空|父委派调用与本次工具或模型调用。根工具取 call.call_id 或 call_id，子工具的 call_key 保留在 payload，按命名空间解释|
|kind / status|展示事件名 / 状态或空|取 type、status 和终态映射。模型用量按 call_id，窗口按 scope，活动按 id 合并|
|payload|已由出口脱敏、限长的展示对象|kind 与 payload.type 必须相同。工具预览和 knowledge_sources 随 tool_calls，完整 GenUI 随 ui_specs，产物随 artifacts。无原始模型对象、配置或临时凭据|
|through|本轮最近一次快照覆盖的最后一个输入序号|快照冻结时的水位，终态帧本身不计入。落库成功后才能把 completed 作为权威结果。保存失败不抬升已提交历史|

## 顺序与终态

- 按单次执行的队列顺序处理。显式输入序号不超过已处理值时丢弃，跳号拒绝，重新读取权威快照。相同文本没有内容去重。工具先于对应步骤到达时沿用有界暂存，按调用 ID 与 batch_index 关联。子 Agent 按原作用域和父调用展示。
- 暂停后不再接收本次运行的业务增量，重新提交需要原助手消息和当前中断绑定。恢复沿用步骤、卡片、计时与展示事件。用量未关闭项在失败或停止时归为 unknown。终态后仅允许最后一次 done，传输中断不产生用户停止。
- 刷新按历史快照替换。断线后等待后台业务提交，再拉历史。用户显式停止走原取消链路。未读仍由浏览器根据当前会话、滚动位置和可见变化计算，刷新与切换不会携带前一会话的未读标记。
- [共享合成样本](../../tests/fixtures/phase4-execution.json) 中 live 是顺序帧，history 是已提交助手项，disconnect_after 是截断位置，terminals 提供失败、停止和审批分支，resume 是原助手的新尝试。Python 见 [投影测试](../../tests/test_execution_trace.py)，前端见 [原聊天 Hook 测试](../../frontend/tests/chat-stream.test.tsx)。测试覆盖用量、子轨迹、来源、产物、卡片、刷新与未读，样本不含真实用户数据。

## 实时、历史和恢复

`chat_messages.execution_snapshot` 为非空 JSONB。用户消息、任务报告和尚未产生执行记录的消息可为空对象。完整快照包含 `run_id`、`through`、`steps`、`observations` 和 `timings`。根步骤按 ordinal，工具按 batch_index，思考和正文依 content_blocks 交错展示。`observations` 保存合并后的子 Agent 及用量记录。`display_metadata` 保留任务来源、报告等业务上下文。最终正文、执行总时长、ui_specs、附件及产物引用保持独立，审批与提问仍读事务内待交互投影，恢复重验归属、批次、过期与原轮能力。

`api/executionReceiver.ts` 校验请求路径、消息和运行绑定，忽略已经消费的序号，拒绝同一 event_id 占用新序号。只有覆盖缺口的权威快照才能越过序号空洞。终态后业务帧失效。幂等重放的快照保留最初提交的 run_id 和水位。`useExecutionEvents` 在非文本事件之前冲刷待处理文本。历史和完成使用同一组步骤与观测，避免双计用量、重复正文或临时卡片复活。收到已确认消息的传输缺口时立即同步，若尚未提交最多在 250、1000、2500 ms 后各补读一次，切换上下文中止。没有收到回执的发送保留请求标识和待确认提示。普通聊天正文无常驻轮询。

`lib/timeline.ts` 先收集已观测的调用与子节点，再按父作用域和调用 ID 连边。根委派使用真实工具项，前缀缺父时保留独立子节点，不推测同名工具或构造虚假委派。知识链接只接受结构化来源，打开时重新授权。产物仍按消息正文和卡片提取引用，源文件读取重验权限。

[跨端预期](../../tests/fixtures/phase5-execution.json) 固定提交快照、事件 ID、父子关系和提问。与 Phase 4 输入一起用于 [序列与父子反例](../../frontend/tests/execution-projection.test.ts) 和 [聊天状态回归](../../frontend/tests/chat-stream.test.tsx)。迁移及回退见[部署](../deployment.md#升级回滚与备份)。

## 从图到可见内容

一次消息对允许多轮根 AIMessage。output/events.py 并发排空 v3 消息、工具与 custom 流，AssistantStepAccumulator 保持步骤与批内声明顺序，ExecutionProjection 合并观测、耗时和快照。内部选择器用 TAG_NOSTREAM 隔离，选择阶段只经受限 custom 通道进入展示。不要按 JSON 外形过滤正文。

根步骤的 assistant_step_started、assistant_text_delta、assistant_tool_call、assistant_tool_result 和 assistant_step_completed 位于业务信封内。模型声明工具时为 queued，观测到执行才记录开始。快工具不等同批慢工具，结果按调用 ID 对齐。审批等待不计执行时间。中断、失败和取消保留已有步骤，未返回的结果不能推断为成功。

工具前后按 content_kind 合并相邻同类增量，content_blocks 保持思考和正文的顺序。模型末轮为空时跳过纯推理、空白、带工具或仅有截断标记的步骤，回退到本轮最近的有效正文。只有推理时报告无可保存答复。展示副本脱敏限长，截断标记不重复添加。is_final 由服务端确认。见[推理协议](custom-models.md#推理协议与有序内容)和[执行展示](agent-execution-display.md)。
