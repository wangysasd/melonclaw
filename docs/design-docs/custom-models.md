# 数据库模型目录与供应商配置

- 状态：已实现（23 家纯 chat 供应商、两级 scope、用户 Key 覆盖、卡片+弹窗交互）
- 背景与目标：模型与凭据由用户登录后配置，管理员配置全局内置模型，普通用户配置个人模型。初始化不创建默认模型，运行时不提供环境变量模型兜底。
- 设计：供应商卡片分组与两层弹窗交互；保留 MelonClaw 供应商、模型与个人 Key 三表结构；权限沿用两级 scope：admin 配全局共享（默认给全员），用户配私有，各人启用的集合不一样。

## 方案概览

### 数据模型

- `model_providers` 表：`provider_key`（全局唯一）、scope（数据库及管理接口仅允许 `global`，管理员维护）、source_type（`system`=23 家种子 / `manual`=新建）、display_name、provider_type（`openai_compatible` 或 `anthropic`）、base_url、api_key（共享 Key，只写不回读）、models_endpoint、enabled、created_by、version。
- `model_configs` 表：`model_key`（全局唯一，对外模型 ID 统一为 `model_key`）、`provider_key`（FK → 供应商，RESTRICT）、scope（`global`=管理员共享 / `user`=用户个人）、source_type（`system`=种子 / `manual`=新建）、display_name、model_name（远端真实名）、enabled、is_default（部分唯一索引全局至多一行、每个用户至多一行）、input_modalities、created_by、version。
- `provider_user_keys` 表：`(provider_key,user_id)` 唯一，用户在共享供应商上的 Key 覆盖；全局模型运行时优先级 用户Key > 共享Key > 指定环境变量，个人模型仅使用个人 Key；供应商删除时级联清理。
- `version` 列每次更新自增，进 `ResolvedModel.config_version/provider_version` 与 Agent 缓存键：密钥轮换、改 Base URL 等变更下一条消息即生效。
- 聊天模型按 `provider_type` 走 OpenAI Completions 或 Anthropic Messages。种子仍是 `openai_compatible`。聊天目录只支持 chat。不含 embedding/rerank 能力与多 base_url。
- 初始化 23 家供应商模板，全部停用、无 Key、无环境变量引用；不写 model_configs。供应商模板按 `INSERT ... ON CONFLICT DO NOTHING` 补录，不覆盖配置。

手动添加和远端候选添加均由服务端生成内部 `model_key`。调用创建 API 时也可省略 `model_key`。

### 手动模型连接测试

手动添加聊天模型时可在创建前选择「测试链接」。服务端从已保存供应商读取地址、协议、请求头和扩展请求体，按模型 scope 及当前登录用户解析有效 Key，使用填写的模型 ID 发送固定短文本“请回复：OK”，最多请求 32 个输出 token。OpenAI 兼容与 Anthropic 分别使用对应聊天接口；返回非空文本即成功，不依赖固定回复内容。请求最多等待 30 秒，响应最多 1 MiB，同时限制全局并发。请求可能计费，页面在测试前提示；不保存模型、不返回模型正文、凭据或远端原始错误。修改模型 ID 或切换供应商会清除旧结果，失败不阻止创建。

`POST /api/models/probe` 使用 JWT 当前身份，接受 `provider_key`、`scope` 和 `model_name`，全局模型仅管理员可测并采用个人 Key → 共享 Key → 显式环境变量；个人模型只用个人 Key。测试只证明当前用户的简单文本请求在当时成功，不验证图片、上下文窗口或工具调用，也不保证其他用户可用。它沿用聊天供应商的网络访问边界，包括管理员配置的内网供应商地址；不使用用户提交的临时地址。真实服务联调需要有效凭据与供应商额度。

### 聊天模型图片输入

手动添加、从远端候选添加和已有聊天模型的行内「编辑」区均提供「支持图片输入」。Web 手动添加与远端候选默认勾选，可按供应商实际能力取消。API 创建时省略该字段仍默认为文本输入。

`POST /api/models` 和 `PATCH /api/models/{model_key}` 接受可选布尔字段 `supports_image_input`。新建时写入 `["text"]` 或 `["text", "image"]`。更新时只添加或移除 `image`，省略字段时保留已有能力。权限沿用全局模型和个人模型编辑规则。文档 OCR 走固定服务。

管理列表和聊天目录通过 `input_modalities` 回显能力，聊天输入区、后端执行检查和模型适配器使用同一字段。更新沿用模型版本和资源缓存失效链路，无数据库迁移。

### 解析链路

- `GET /api/models` 返回当前用户可见的模型行（global + 自己的 user scope）转换的目录；未配置 api_key 的模型 `available=false`，不进选择器可用项。没有可用模型时 default_model_id 为空，不补造目录条目。
- 聊天、图片附件、审批恢复、任务、缓存和使用量事件共用 model_key。model_id 是协议字段，数据库 UUID 和远端 model_name 不参与选择。显式键必须匹配 [a-z0-9][a-z0-9_-]{0,63}，重新校验可见性、开关和凭据。
- 默认模型解析（`model_id=None`）：可用个人默认 → 可用全局默认 → 首个可用内置模型 → 首个可用个人模型 → 提示先配置模型。`is_default` 由管理端 `PATCH /api/models/{model_key}` 切换（单事务清旧默认置新默认）。
- 已完成请求重放只读消息中的模型展示快照。继续执行必须能解析原模型，缺失、停用、越权或无凭据时拒绝。排队时选择的模型失效会阻止发送。

### 管理 API 与权限矩阵

- `GET /api/models/manage`（可管理全集）、`POST /api/models`、`PATCH/DELETE /api/models/{model_key}`，与 MCP 管理路由同风格；供应商一组：`GET/POST /api/model-providers`、`PATCH/DELETE /api/model-providers/{key}`、`POST /api/model-providers/test-connection`、`GET .../remote-models`、`PUT/DELETE .../my-key`。
- 供应商仅 admin/owner 可管理，创建时必须为 global；普通用户不能创建供应商。模型仍分 global（管理员管理，全员可用）和 user（本人管理）。普通用户通过既有供应商填写个人 API Key、管理个人模型；「已启用」分组仅反映自己的 Key 是否配置，与共享模型可用性分开。
- **api_key 只写不回读**：所有响应只带 `has_api_key/has_my_key/effective_has_key` 布尔位；更新时 `api_key` 缺省表示保留已存密钥；用户 Key 清除走删除接口。
- **删除权限**：内置供应商模板不可删除；模型不受 source_type 限制，管理员可删除全局模型，用户可删除自己的个人模型。

### 前端

- 资源管理「模型」Tab（`ModelProviders.tsx`）：搜索 + 已启用/未启用分组卡片（大卡含 Base URL、启用模型名称与模型数；名称在 Base URL 下方以 12px 单行显示，超长省略且悬停可查看完整列表，绿点表启用，logo 见 `providerIcons.ts`）+ 新增供应商 + 刷新；只有管理员可新增供应商，普通用户按个人 Key 配置状态分组；点击卡片：有写权限进供应商弹窗，否则进“我的 Key”弹窗；卡片 footer「管理模型」进供应商内模型弹窗。
- 供应商弹窗：标识（编辑禁用）、显示名、Base URL、API Key（编辑留空保持不变）、模型列表端点、启用开关、删除（非 system）；底部左侧测试连接，右侧取消/确定。
- 模型管理弹窗：已启用模型表（启停/移除；管理员设全局默认，用户设个人默认）+ 从远端获取 + 手动添加；进入远端页签时自动获取，提供刷新及失败提示；远端候选支持搜索，一键启用自动 slugify 生成 `model_key` 并去重；无写权限时只读。
- 发送按钮旁的模型选择器自动包含可见模型，可用性按有效 Key（我的优先）判定，无需额外接线。

## 关键取舍

管理页按身份和刷新轮次合并在途目录读取。页面卸载或切换身份时取消旧请求并丢弃迟到结果，手动刷新及保存后重新读取供应商和模型。

- **适配器只有两种**：`adapter_type` 仍是唯一分派键。`openai_compatible` 走 `ChatOpenAI`，可带扩展请求体和思考格式。`anthropic` 走 `ChatAnthropic`，参数与 Yuxi 相同：模型名、API Key、Base URL，另把本项目的输出预留写成 `max_tokens`。不传 temperature，也不发送扩展请求体。一行供应商只有一个 Base URL。
- **不做模型共享给指定用户/租户**：供应商固定为 `global`，模型仅允许 `global/user`，不预留 `tenant`。
- 同批升级消息、任务定义、快照与回执。客户端刷新后从服务端目录重新选择，不读取浏览器旧选择。见[切换手册](../database-cutover.md)。
- **目录来源收敛到服务端**（`runtime.models(user_id)`），前端选择器零改动拿到完整列表。
- **供应商模板与模型分离**：保留 OpenAI 等供应商模板，但不预置任何模型或凭据。

## 失败与安全边界

- 模型解析失败（不存在/不可见/停用/缺 Key）统一报"所选模型不存在或当前不可用"或"所选模型未配置 API Key"，不回显细节。
- 凭据硬规则同 MCP：模型连接信息与环境变量名显式存储在 DB 行内；只通过管理员配置的 `api_key_env` 读取共享凭据，不展开任意 `${VAR}` 占位符。
- 模型和供应商写入在事务提交后由 resource_change 发布失效，作用范围由资源归属决定。见[环境变量与准备缓存](environment-and-preparation.md)。工作台加载模型目录时选择可用默认项或首个可用项，不读写浏览器的历史模型选择。
- **无隐式模型**：Settings 不携带模型连接参数，Agent 必须接收数据库解析后的 ResolvedModel；无模型不影响服务启动。

## 验证方式

- `tests/test_model_configs.py`：载荷校验、api_key 不泄漏断言、解析与 cache_key、完整权限矩阵、种子行删除保护、默认模型切换权限。
- `tests/test_bootstrap.py`：供应商模板无凭据、全部停用，忽略模型环境变量。
- `tests/test_runtime_models.py`：空目录、无 Key 不可用、无默认时提示配置、权限与个人 Key 隔离。
- `tests/test_schema.py`：表结构约束（model_key 唯一、source_type CHECK、is_default 部分唯一索引、created_by 外键）。
- 端到端：初始化后目录为空 → 登录配置 Key 和模型 → 管理员模型全员可见，个人模型仅本人可见。


## 供应商编辑与高级配置（2026-09-27）

点击供应商卡片后，管理员进入「编辑供应商」双列表单：Provider ID 编辑时锁定，Provider Type 可选 OpenAI Completions API 或 Anthropic Messages API；名称、Base URL、API Key Env、API Key、Models Endpoint 可修改。选中 Anthropic 时隐藏思考输出格式和扩展配置，保存时清空扩展配置。状态独占一行，「高级配置」默认收起，点击后展开。「确定」保存表单中的启用状态；内置供应商不能删除，手动创建的供应商仍需先移除模型才能删除。普通用户沿用个人 Key 弹窗，无权修改共享供应商。

高级配置存放于 `model_providers.api_key_env / request_headers / extra_config`：

- API Key Env 仅接受大写、以 `_API_KEY` 或 `_ACCESS_TOKEN` 结尾的变量名。全局模型凭据优先级：个人 Key → 数据库共享 Key → 指定环境变量；个人模型只使用个人 Key。初始化不读取环境变量或复制凭据。修改环境变量后重启服务。

- 请求头 JSON 是字符串键值对象，聊天通过 OpenAI 或 Anthropic 客户端的 `default_headers` 注入，远端模型列表请求也携带这些头。保存后只返回 `has_request_headers`，绝不回显值；编辑时留空保留，`{}` 清空。禁止覆盖 Authorization、Host、Cookie、Content-Type 等认证/传输控制头。Anthropic 另外保留 `x-api-key` 给凭据解析链路，切换协议时也校验已保存的头。拒绝 CR/LF、非 ASCII 和重复头名。
- 扩展配置 JSON 是 OpenAI Completions 的附加请求体，通过 `ChatOpenAI.extra_body` 注入，不是任意 SDK 构造参数。Anthropic 不接收这组字段，保存时必须为空。支持供应商自定义参数，如 `{"enable_thinking": true}`。不用于模型列表 GET；禁止覆盖模型、消息、工具和流式协议，也拒绝嵌套凭据字段、非有限数和超过 16 KiB 的对象。该配置可回显，请勿写入秘密。

管理员保存走现有 API 权限检查。供应商更新与模型创建复用模型目录事务锁，锁内校验最终供应商协议和有效扩展配置。提交后发布资源失效并递增供应商版本，后续运行重建模型实例。没有新增 Agent 工具或 HITL 条目，既有文件和 Shell 权限不变；开发模拟身份仍非生产认证。请求失败不回显请求头或连接异常详情。

当前模型与供应商字段由 schema.py 定义，业务读取不增加旧字段兜底。首次建库与已登记保留数据升级分别使用 db-init/db-update；配置编辑不需要重建数据库。

验证：`scripts/check.sh` 覆盖前后端检查，新增用例验证表单保存/非法 JSON、凭据优先级、头部不回显、模型构造参数与协议保护。真实供应商调用需有效 Key 和远端服务，本次不发送付费模型请求。

请求头同时从模型 repr 隐藏，并通过 `lc_secrets` 在 LangChain 序列化中脱敏，防止进入模型追踪元信息。实际 API 创建/更新/回读/清空/启用验证通过。附加请求体语义见 [ChatOpenAI 官方参考](https://reference.langchain.com/python/langchain-openai/chat_models/base/ChatOpenAI)。

供应商信息区的 Base URL 与 Model 使用同宽标签对齐，行间距 4px；管理模型按钮靠左。

供应商编辑弹窗由「确定」保存配置，启用状态完全由表单中的状态开关决定；「测试连接」不会保存。

供应商新增/编辑弹窗的「测试连接」使用当前表单临时请求 Models Endpoint；测试请求使用表单当前协议。Anthropic 的 Base URL 使用服务根地址或网关前缀，SDK 追加 `/v1/messages`。连接测试和远端模型列表默认追加 `/v1/models`，复用显式 Models Endpoint、`x-api-key` 与 `anthropic-version` 请求头规则。OpenAI 连接测试在端点留空时使用 Base URL + `/models`。显式输入 Key 优先，编辑时留空按个人 Key → 数据库共享 Key → 当前表单指定环境变量解析；请求头留空沿用已保存值。该只读接口只返回模型数量，不保存配置、不回显响应正文或凭据，且仅允许 admin/owner。它验证模型列表 GET，不代表聊天补全也能工作。


## 个人供应商与全局供应商独立启用（2026-09-27）

状态：已实现。

管理员的供应商 enabled 开关只控制 global 内置模型。普通用户配置个人 Key 即可获取远端候选、添加 user 模型，不要求管理员开启供应商，也不修改全局开关。个人模型只对本人可见，目录、显式选择和默认模型解析均只检查模型自身 enabled 与个人 Key；清除个人 Key 后不可用，不回落到共享凭据。全局模型保留个人 Key 优先于共享 Key 的已有规则，但仍受管理员的供应商开关控制。

数据流：创建接口按 scope 检查全局开关或个人 Key；ChatRuntime._model_api_key 统一解析凭据，core/model_catalog.py 按 scope 判断供应商开关。普通用户远端列表调用只使用个人 Key。连接地址和高级配置仍由管理员维护，不代表个人供应商配置完全复制。开发模拟身份的安全边界不变。

完成数据库升级后，管理员关闭某供应商，普通用户配置个人 Key 并添加模型，应能在自定义分组选择；另一用户不可见，清除 Key 后不可调用。自动测试覆盖创建权限、目录可用性、默认与显式解析、凭据隔离和远端列表。真实外部模型调用需要有效个人 Key，本次不发送付费请求。

## 初始化与保留数据升级

首次建库按 schema.py 创建当前表结构，只补录无凭据且停用的供应商模板，不创建模型。管理员登录后配置供应商及全局模型；普通用户设置个人 Key 与个人模型。没有可用模型时提示配置，不生成环境变量模型。

已有数据库按[数据库变更流程](../ARCHITECTURE.md#6-数据库变更流程)运行已登记升级，启动不自动建表或升级。本文不保留早期删除模型表、清空凭据或重建业务库的操作步骤；日常配置与文档整理均不需要这些操作。

### 协议切换地址

编辑内置供应商切换 Provider Type 时，已核实的协议地址自动填入 Base URL；表中未确认 Anthropic 地址的八个内置供应商禁用该协议选项；已保存的配置不会被自动改写。手动供应商保留协议选择及当前地址。可手动修改，保存后生效；切换不会修改独立的 Models Endpoint，请按实际服务检查。聊天模型调用中，OpenAI Chat Completions 追加 `/chat/completions`，Anthropic Messages 追加 `/v1/messages`。OpenAI 模型或请求可能由 LangChain 选择 Responses API，实际路径可能不同；模型列表端点仅用于列表请求，编辑页通过提示图标说明其用途。预设依据 [DeepSeek](https://api-docs.deepseek.com/guides/anthropic_api/)、[阿里云](https://docs.bailian.console.aliyun.com/en/model-studio/claude-code)、[Qwen](https://qwen.ai/blog?id=qwen3.7&locale=en)、[智谱](https://zcode.z.ai/en/docs/configuration)、[小米](https://mimo.mi.com/docs/integration/claudecode) 和 [OpenRouter](https://openrouter.ai/docs/guides/coding-agents/claude-code-integration)。

## 推理协议与有序内容

默认按标准 OpenAI 解析；管理员在供应商编辑弹窗的「高级配置 → 思考输出格式」中显式选择协议，下拉框紧邻「扩展配置 JSON」上方。四个选项为「标准 OpenAI（默认）」「独立思考字段（DeepSeek）」「正文 think 标签（MiniMax）」「思考详情字段（OpenRouter）」。选择与手动 JSON 编辑共用既有 `model_providers.extra_config._melonclaw.reasoning_format`，无重复状态；切换时保留其余请求字段，JSON 无效时提示错误而不覆盖草稿。这是本地配置，不发给供应商，不增加数据库字段。设置适用于该供应商下的模型。其余 `extra_config` 仍作为供应商请求体（例如按需配置 `reasoning_split`）。不按 URL、供应商名字或模型类型猜测协议。

| 格式 | 展示输入 | 请求回传 |
|---|---|---|
| `openai` | 原有 LangChain 标准内容块 | 框架标准路径 |
| `reasoning_content` | 独立字符串思考与正文 | 完整原始独立字段与正文 |
| `think_tags` | 仅在此格式下增量识别正文内标签 | 完整原始 content（含标签） |
| `reasoning_details` | 可读 text / summary | 完整原始片段序列，包括签名、格式和加密数据 |

`ProviderChatOpenAI` 同时处理 SSE、完整消息和后续工具请求。图 Checkpoint 保存完整协议字段；UI 使用脱敏、限长的展示块，两者分开。`reasoning_details` 的原始片段以无索引包保存，避免 LangChain 的索引合并把重复 format 或 signature 拼接破坏；请求按原顺序展开。加密与签名不显示为思考。依赖升级后复跑 tests/test_reasoning_protocol.py。

SSE 文本增量带 `content_kind`，步骤快照 `content_blocks` 保留 reasoning → text → reasoning 的顺序。前端按动画帧合并相邻同类增量，不跨类别合并。每段连续思考在执行时间线中成为一个独立条目；工具前后的思考按实际顺序分居工具两侧，生成期间直接展示，结束后各段可独立折叠。最终正文只抽取 text，执行区域仍可查看最后一步的思考。未闭合标签继续作为推理文本保存；未声明标签协议时普通文本原样显示。完成快照、失败/取消、恢复和刷新复用同一结构，不根据 JSON 外观过滤正文。


[DeepSeek 思考模式](https://api-docs.deepseek.com/guides/thinking_mode/)、[MiniMax OpenAI 兼容接口](https://platform.minimax.io/docs/api-reference/text-openai-api)、[OpenRouter 推理字段](https://openrouter.ai/docs/guides/best-practices/reasoning-tokens)。
