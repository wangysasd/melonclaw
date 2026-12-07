# 对话附件链路第一批优化与框架对齐

状态：已完成
开始日期：2026-12-06
完成日期：2026-12-06

## 目标

围绕已升级的 `langchain==1.5.2` / `langgraph==1.2.25` / `deepagents==0.7.44`（并为 `langchain-core>=1.9` 自动消息 ID 做好前瞻兼容），完成对话附件与多模态边界的第一批低风险高收益修复：合成消息过滤与非 UUID 容错、LangChain v1 标准图像内容块、单轮缓存与工作区 N+1 去重、`ModelProfile` 模态补齐与框架异常透传、图片 EXIF 方向校正、OCR 信号量与超时顺序修正、小文档直写 `index.md` 与 `.xlsx` 流式读取，并通过全量检查。

## 背景

- 现状设计见 [附件上传与处理](../../design-docs/chat-attachment-processing.md) 与 [附件存储、绑定与权限](../../design-docs/chat-attachments.md)。
- `AttachmentHydrationMiddleware` 当前仅排除 `is_turn_note`，未过滤 `langchain_core` 通知类合成 `HumanMessage`（`summarization` / `read_file_media`），且 `hydration_provider` 直接 `UUID(...)` 解析；升级到 `langchain-core>=1.9` 后自动分配的 `lc_<uuid4>` ID 会触发 `ValueError`。
- 图像块仍硬编码 OpenAI 专有 `image_url`，未对齐已支持 Anthropic/OpenAI 双协议的 LangChain v1 标准 `image` 块；单次工具循环每次模型调用重复查库且每个附件重复查工作区。
- `core/chat_model.py` 的 `_with_profile` 缺少 `audio_inputs` / `video_inputs` / `image_tool_message` / `pdf_tool_message`（`UnsupportedContentMiddleware` 将缺失视为支持），且 `ModelInvalidRequestError` / OpenAI 侧 `ModelRefusalError` 被包进 `ModelInvocationError`。
- `attachment_images.py` 的 PNG/JPEG 分支未做 EXIF 方向校正；`_parse_one` 在获取信号量前启动 `asyncio.timeout`；`documents.py` 对短文档仍强制拆出 `part-001.md` 造成多余 `read_file` 往返，`_parse_xlsx` 整文件读入 `BytesIO`。

## 步骤

- [x] 记录 `note/note.md` 与执行计划
- [x] 修复 `AttachmentHydrationMiddleware`、`AgentContext` 与 `AttachmentService`（合成消息过滤、非 UUID 容错、v1 标准图像块、单轮缓存与工作区查询去重、信号量与超时顺序）
- [x] 在 `core/chat_model.py`、`core/agent_errors.py`、`core/agent_controls.py` 补齐 `ModelProfile` 模态声明并安全透传 `ModelInvalidRequestError` / `ModelRefusalError`
- [x] 修复 `services/attachment_images.py` EXIF 方向校正与 `parsers/documents.py` 小文档直写 `index.md` / `.xlsx` 流式读取
- [x] 补齐并更新单元测试与回归测试
- [x] 同步设计文档、归档执行计划并运行 `scripts/check.sh`

## 验收标准

- 合成通知消息（`lc_source="summarization"` / `"read_file_media"`、含 `id="lc_<uuid4>"`）不会阻断真实用户消息附件水合，且非 UUID `message_id` 安全返回空列表而不抛异常。
- 视觉模型出站使用 LangChain v1 标准 `{"type": "image", "base64": ..., "mime_type": ...}` 块，兼容 `ProviderChatOpenAI`（含各推理协议）与 `ProviderChatAnthropic`，且追踪脱敏不泄露 base64。
- 同一次 Agent 运行的多步工具循环只调用一次 `attachment_hydration_provider`，新运行（含恢复）重新查库；单消息多附件只查一次同工作区归属。
- `build_chat_model` 显式写入完整模态 profile 字段；`ProviderChatOpenAI` / `ProviderChatAnthropic` 透传脱敏 `ModelInvalidRequestError` 与 `ModelRefusalError`，不向用户泄露供应商原始错误正文。
- 带非 1 EXIF Orientation 的 JPEG/PNG 经 `OutboundImageEncoder` 后像素方向正确，普通无旋转小图仍零重编码直返原字节。
- `_parse_one` 先获取并发信号量再启动超时计时。
- 不超过内联阈值的派生文档直接写入 `index.md`（不生成冗余 `part-001.md`），超过阈值仍按 `part-NNN.md` 分片；无扩展名 `blob` 的 `.xlsx` 流式解析通过。
- `scripts/check.sh` 全部通过，明确区分通过与因缺外部环境跳过的项。

## 决策日志

| 日期 | 决策 | 原因 |
|---|---|---|
| 2026-12-06 | 单轮附件水合缓存挂在 `AgentContext.attachment_hydration_cache`（`repr=False`），且仅存不含 `base64` 的轻量描述符；图片字节复用进程内 `OutboundImageEncoder` 缓存 | `Agent` 实例跨请求复用，挂在每轮新建的 `AgentContext` 上可自然隔离并发请求、避免跨轮陈旧，且 HITL 恢复时自动重验数据库；剥离 `base64` 避免 `dataclasses.asdict` 或外层对象序列化暴露图片字节 |
| 2026-12-06 | `openai_compatible` 在 `ProviderChatOpenAI` 与 `build_chat_model` 显式固定 `use_responses_api=False`，且 `image_tool_message` / `pdf_tool_message` 设为 `False`；`anthropic` 随 `image`/`file` 模态同步开启 | `langchain-openai` 省略 `use_responses_api` 时会对 `gpt-5-pro` 等模型自动切到 Responses API，与 `ProviderChatOpenAI._get_request_payload` 的 Chat Completions 假设及 Profile 冲突；固定协议确保工具图片由 `UnsupportedContentMiddleware` 提前降级而非撞 400 或抛 `ValueError` |
| 2026-12-06 | `ProviderChatOpenAI` 在全部 4 种 `reasoning_format` 下保留非流式与流式 OpenAI `refusal` 标准块（含先输出正文再分片拒答、仅 `finish_reason="refusal"` 无文案） | `langchain-openai` 流式 `delta.refusal` 与自定义推理格式重建 `content` 时会丢失标准 `refusal` 块，导致官方 `ModelRefusalMiddleware` 漏判；补齐标准块后统一归类为 `model_refusal` |
| 2026-12-06 | `ModelInvalidRequestError` 在包装层重抛为同类型脱敏消息并剥离 `__cause__`（`from None`） | 既让 DeepAgents `FilesystemMiddleware` 捕获 `ModelInvalidRequestError` 对工作区 `read_file` 媒体触发自动降级重试，又阻断原始供应商错误正文沿异常链进入追踪/日志；用户直传图片若遭远端拒绝则直接呈现脱敏错误，不自动静默丢图 |
| 2026-12-06 | `AttachmentHydrationMiddleware` 已知业务 `user_message_id` 时仅匹配精确 ID 或 `merge_text_messages` 显式记录的 `_melonclaw_merged_ids`；摘要裁掉当前消息时在摘要消息上附加不含原图的轻量附件提醒 | 绝不把当前轮附件误挂到其他历史用户消息；长工具循环触发摘要后仍保留本轮文档路径、ZIP ID 及“图片原消息已摘要”的可见提示 |
| 2026-12-06 | OCR `_parse_one` 排队等待使用独立超时并与 `lease_lost` 事件竞态，获取信号量后立即复验数据库租约再出站调用 DeepSeek OCR | 限制排队积压并阻断已失租旧尝试发起重复远端 OCR 调用与计费，取消排队时清理状态且不泄漏信号量名额 |
| 2026-12-06 | `attachment_images.py` 仅对有效 EXIF 方向 `2..8` 做像素转置，并单独容错损坏的可选 EXIF 元数据 | 避免带损坏 `Raw profile type exif` 的合法 PNG 在 `getexif()` 抛 `ValueError` 沦为不可用，同时保留透明度与正常旋转校正 |
| 2026-12-06 | 派生正文不超过 `16_000` 字符直接写入 `index.md`，超过时维持 `100_000` 字符分片 | 16K 字符远低于 `read_file` 20K token 卸载阈值，常见短文档与 OCR 可省去目录→`part-001.md` 二次往返（若行数超过 `read_file` 默认 1,000 行仍按 `offset`/`limit` 分页读取） |
| 2026-12-06 | `_parse_xlsx` 改为 `with source.open("rb") as handle: load_workbook(handle, ...)`，并在 `_markdown_table` / `_workbook_text` 按 `max_chars` 提前截停 | 既兼容无扩展名 `blob` 存储约定、消除原件 `BytesIO` 整文件拷贝，又在行渲染前按字符预算提前中止超大表格物化 |

## 风险与边界

- `ModelInvalidRequestError` 自动降级重试由 DeepAgents `FilesystemMiddleware` 提供，仅覆盖 `read_file` 读取的工作区媒体；用户直传图片若遭远端模型拒绝，直接向用户返回脱敏错误，不静默丢弃图片重试。
- OCR 并发排队仍发生在上传/解析 HTTP 请求生命周期内（受排队超时、解析超时与失租复验保护），大文件全异步化归属后续独立方案。
- 历史多轮附件上下文可见性与 `FilesystemMiddleware(offload_binary_content=True)` 不在本批范围内。

## 验证记录（2026-12-06）

- 定向测试：`uv run pytest -v tests/test_result_hydration.py tests/test_attachments.py tests/test_model_failure_origin.py tests/test_anthropic_multiturn_and_turn_injection.py tests/test_langfuse_privacy.py tests/test_architecture.py` — **51 passed**。
- 全量离线检查：`scripts/check.sh` — **全部通过**（`git diff --check`、`compileall`、`pytest` 1266 passed / 134 skipped / 2 xfailed、`ruff`、`uv lock --check`、`eslint`、`tsc --noEmit`、`vitest`）。
- 隔离临时 PostgreSQL（含 `pgvector`）全量与补跑测试：
  - 首轮全量：**1374 passed, 25 skipped, 2 xfailed, 1 failed**（`tests/test_attachment_processing_postgres.py` 等附件与核心集成测试全部通过；唯一失败项为无关的 `tests/test_sms_postgres.py::test_registration_verification_end_to_end`）；
  - 使用含 `test` 库名补跑此前跳过的 22 个知识库 PG 用例及附件/schema PG 用例（共 27 项，0 跳过）：**26 passed, 1 failed**（唯一失败项为与本次改动无关的既有 SQL 缺陷：`src/melonclaw/repository/knowledge_search.py:216` 在 `test_knowledge_search_postgres.py::test_open_text_limits_offsets_and_retained_published_history` 报 `column c.document_id does not exist`）。
- 真实 DeepSeek OCR（隔离临时库与工作区）：
  - 2 页合成 PDF 同步 OCR 返回 `processed`，派生目录仅生成内联 `index.md`（无 `part-001.md`），两页正文完整识别；
  - EXIF Orientation=6 旋转 JPEG 视觉出站正确校正为正立 `(240, 120)`，同图经真实 OCR 补识别返回 `processed` 且直写 `index.md`；
  - 无扩展名 `blob` 的 `.xlsx` 后台流式解析返回 `processed` 且直写 `index.md`。
- 真实线上模型实测（读取开发库已启用配置，使用 `InMemorySaver` 与临时工作区，不写开发库）：
  - `deepseek/deepseek-flash`（OpenAI 兼容视觉模型）：接收 LangChain v1 标准 `image` 块 + EXIF 校正后 JPEG，准确识别上方红色、中间白色、下方蓝色（`hydrate_calls=1`）；读取工作区 `/chart.png` 时由 `image_tool_message=False` 经 `UnsupportedContentMiddleware` 提前拦截，未触发 HTTP 400；
  - `zhipuai/glm-4.5-air`（Anthropic 协议纯文本模型）：单次 `read_file` 直接读取内联 `derived/index.md` 并准确回答，多步循环 `hydrate_calls=1`；
  - `zhipuai/glm-5.3-flash`（Anthropic 协议视觉模型）：接收 LangChain v1 标准 `image` 块 + EXIF 校正后 JPEG，准确识别上方红色、下方蓝色、中间白色（`hydrate_calls=1`）；调用 `read_file` 读取工作区纯绿 `/square.png` 时由 `image_tool_message=True` 正常透传至 `tool_result`，模型准确识别为绿色方块。
- 真实 Langfuse 验收（`MELONCLAW_TEST_LANGFUSE_LIVE=true uv run pytest -v tests/test_langfuse_live.py`）：`content-off` 与 `disabled` **PASSED**，`enabled` **FAILED**（与本次改动无关，按用户确认不再继续排查）。
- 审查修复补测（2026-12-06 / 2026-12-07，覆盖 4 项 High、3 项 Medium、2 项 Low 与 Nit；按用户决策不主动禁用原生 LangSmith 追踪，保留异常链 `from None` 剥离与 `AgentContext` 去 `base64`）：
  - 定向回归：`uv run pytest -v tests/test_attachments.py tests/test_model_failure_origin.py tests/test_result_hydration.py` — **39 passed**（覆盖 `from None` 异常链剥离、`AgentContext` 无 `base64` + `Command(resume=...)` 重验、4 种 `reasoning_format` 的真实 `MockTransport` JSON/SSE 拒答含分片与仅 `finish_reason="refusal"`、`gpt-5-pro` 固定 `use_responses_api=False`、严格消息锚点 + `merge_text_messages` 合并来源 + 摘要轻量提醒、OCR 排队超时/取消/失租拦截、损坏 EXIF 透明 PNG 与非法 orientation 容错、超大 `.xlsx` 提前截停）。
  - 隔离临时 PostgreSQL（跑完已删除）：`tests/test_attachment_processing_postgres.py` 与 `tests/test_task_history.py` — **13 passed, 0 skipped**。
  - 全量离线检查：`scripts/check.sh` — **全部通过**。

