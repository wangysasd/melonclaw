# 配置与手动启动

Web 在每次应用启动时解析 Settings、准备持久目录并复用该实例。部署参数变更后重启。CLI 每次调用独立加载，个人资源仍从业务库读取。

首次使用请先按[快速启动](../README.md#快速启动)安装依赖并初始化数据库。本文补充可选配置和手动启动方式。

## 数据库连接

本地开发使用根目录 `.env`；Linux 标准部署使用 `/etc/melonclaw/melonclaw.env`。如需其他外部文件，可设置 `MELONCLAW_ENV_FILE` 指向该文件。`DATABASE_URL` 必须指向已创建的 PostgreSQL 数据库，应用账号需要连接和建表权限。连接格式见 [.env.example](../.env.example)；用户名或密码中的 URL 特殊字符需百分号编码。

首次准备数据库请参阅 [PostgreSQL 准备指南](postgresql-setup.md)，完成账号创建、数据库创建和连接验证。

首次建库执行 `uv run melonclaw-db-init`，保留历史数据的升级执行 `uv run melonclaw-db-update`。CLI 与服务按相同规则加载配置：显式 `MELONCLAW_ENV_FILE` 优先，其次标准 Linux 配置文件，再回退到仓库根目录 `.env`。服务启动不会自动建表或升级；不要用反复初始化来排查连接问题。

个人环境变量启用后覆盖同名共享值；MCP 配置中的 `${VAR}` 从服务进程环境读取。

## 配置示例与测试隔离

根 [.env.example](../.env.example) 提供完整参数，默认 dev 仅供可信本机使用。[生产模板](../ops/melonclaw.env.example) 使用 prod 和外部目录。进程已导出的值优先，应用再按指定文件、Linux 标准文件、根 .env 的顺序选择一个配置来源。显式启动脚本和 pgvector 脚本的选择规则见各自手册。

两份示例共享登录、可信来源、审计通知、短信与找回、运营信息、任务和固定识别配置。生产模板省略的聊天预算、工具池、附件限制、知识作业、缓存与追踪参数可按根示例显式设置。可选监控默认关闭，不能覆盖禁用媒体上传的保护。固定嵌入四项须一起配置，当前维度为 1024。旧嵌入迁移还需要与原端点及模型一致。

常规检查不需要专用测试库。数据库切换前请按[本机复演](database-cutover.md#本机复演)单独核验。

## 可选环境变量

后端默认读取根目录 `.env`，已导出的同名环境变量优先。完整配置项见 [.env.example](../.env.example)。不要提交 `.env`，也不要在日志、截图或问题反馈中公开实际连接串、Key、Token。

| 变量 | 用途与默认值 |
|---|---|
| `DEEPSEEK_API_KEY` | 内置 DeepSeek 联网搜索、网页读取、聊天语音识别、助手回复朗读和知识库 OCR 的凭据，读取应用选定的环境配置；留空不影响启动。未设置时搜索、网页读取、语音识别、朗读，以及 PDF、Office、图片导入不可用。朗读消耗 DeepSeek 语音合成额度 |
| `KNOWLEDGE_OCR_TIMEOUT_SECONDS` | 知识库 OCR 单次请求时限，默认 180 秒，须为正整数。覆盖连接、上传和读取完整响应；保活换行不延长时限 |
| `MELONCLAW_DATA_DIR` | Skill 等持久资源目录，默认 `~/.melonclaw/data` |
| `MELONCLAW_AUDIT_ALERT_WEBHOOK_URL` | 审计文件写失败时的接收地址。留空则只在应用日志记警告，不会通知负责人。地址由部署者填写，不要写入仓库、日志或问题反馈。只有配置后并用测试接收端确认送达，才能认为负责人会收到通知 |
| `MELONCLAW_AUDIT_ALERT_TIMEOUT_SECONDS` | 告警发送超时，默认 2 秒，最大 30 秒，且必须小于重试间隔 |
| `MELONCLAW_AUDIT_ALERT_RETRY_SECONDS` | 同一次持续写入故障中，通知失败后的重试间隔，默认 300 秒 |
| `MELONCLAW_WORKSPACE_DIR` | 会话与项目文件目录，默认 `~/.melonclaw/workspaces` |
| `MELONCLAW_TASK_EXECUTION_TIMEOUT_SECONDS` | 后台完整运行时限（包含模型解析、历史摘要、Agent 构建和执行），默认 1800 秒，须为正整数 |
| `MELONCLAW_TASK_RESULT_MAX_CHARS` | 任务文字结果上限，默认 200000 字符，超限明确失败并保留部分内容 |
| `profile` | 仅 `dev` 开启免密登录和全员身份切换；直接启动后端时按此值生效 |
| `MELONCLAW_JWT_SECRET` | 登录 JWT 的签名密钥。必须配置，至少 32 个字符；缺失、空白或更短则拒绝启动。不提供公开默认值 |
| `MELONCLAW_TOKEN_TTL_HOURS` | 新签发令牌的有效期小时数。未设置或空白时为 1000。配置后必须是不小于 1 的整数，否则拒绝启动。已发出的令牌仍用自己的过期时间 |
| `MELONCLAW_REPORT_CONTACT_EMAIL` | 投诉页展示的运营邮箱。留空或格式无效时不展示，站内表单仍可用 |
| `MELONCLAW_REPORT_CONTACT_NAME` | 投诉页联系人姓名。只有邮箱有效时才展示，最长 40 字 |
| `MELONCLAW_REPORT_RESPONSE_HOURS` | 承诺响应小时数，1 到 720。只有邮箱有效时才展示；留空或无效则不展示时限 |
| `MELONCLAW_OPERATOR_NAME` | 隐私说明页显示的运营主体，最长 80 个字符。留空可以启动；含控制字符或超长则拒绝启动。申请邮箱复用上面的 `MELONCLAW_REPORT_CONTACT_EMAIL`，见[隐私说明](design-docs/privacy-notice.md) |
| `MELONCLAW_SMS_ENABLED` | 短信验证总开关，默认 false。关闭时不要求阿里云凭据，密码登录不受影响 |
| `MELONCLAW_REGISTRATION_ENABLED` | 自助注册开关，默认 false，且必须同时开启短信。关闭时已绑定用户仍可短信登录 |
| `MELONCLAW_REGISTRATION_INVITE_CODE` | 自助注册共享邀请码。未设置、空串或全空白时不要求输入。配置和输入均去掉首尾空白后区分大小写匹配。修改后重启 Web |
| `MELONCLAW_AGENT_INTERPRETER_ENABLED` | 普通聊天主 Agent 是否启用 QuickJS 解释器（`eval` 与只读联网 PTC），默认 false。关闭时省去解释器系统提示与 `eval` 工具，修改后重启后端生效 |
| `MELONCLAW_AGENT_SEARCH_TOOL_CALL_LIMIT` / `MELONCLAW_AGENT_FETCH_TOOL_CALL_LIMIT` / `MELONCLAW_AGENT_EVAL_TOOL_CALL_LIMIT` / `MELONCLAW_AGENT_TASK_TOOL_CALL_LIMIT` | 单条消息各高频工具软上限，默认 20/20/20/10（`0` 禁用；`task` 仅主 Agent）；超限温和拒止而不中断整轮，`eval` 内部 PTC 仍走独立预算，无人值守保留单工具软限额并由 `TaskRunControl` 控制总预算，详见[运行控制](design-docs/agent-runtime-controls.md) |
| `MELONCLAW_AGENT_TOOL_RESULT_PII_REDACTION_ENABLED` | 工具结果落入 Checkpoint、发往外部 LLM 与 v3 工具事件前是否脱敏常见凭据与已知应用密钥，默认 true |
| `MELONCLAW_MCP_DISCOVERY_TIMEOUT_SECONDS` | 单个 MCP 服务冷发现超时（秒），默认 15，须为正整数 |
| `MELONCLAW_MCP_FAILURE_COOLDOWN_SECONDS` | 单个 MCP 服务瞬时失败后的冷却时间（秒），默认 60，须为正整数；冷却期内不重复阻塞重试 |
| `MELONCLAW_HOST` | Web 监听地址，默认 `127.0.0.1`。由 `core/config.py` 的 `web_bind()` 解析，不进入 Settings |
| `MELONCLAW_PORT` | Web 监听端口，默认 `8000`，必须是整数。同样只经 `web_bind()` 读取 |

启用短信时还须配置 `MELONCLAW_SMS_ACCESS_KEY_ID`、`MELONCLAW_SMS_ACCESS_KEY_SECRET`、`MELONCLAW_SMS_SIGN_NAME`、`MELONCLAW_SMS_TEMPLATE_AUTH`、`MELONCLAW_SMS_TEMPLATE_BIND` 和至少 32 个字符的 `MELONCLAW_PHONE_HMAC_KEY`；可选配置 `MELONCLAW_SMS_TEMPLATE_RESET` 指定找回密码专用模板（留空沿用 `MELONCLAW_SMS_TEMPLATE_AUTH`）。这些值只经 `core/config.py` 读取，不进入前端或 Agent 环境。频控、模板变量和升级步骤见[短信注册与登录](design-docs/sms-registration-login.md)。

持久数据目录和工作区必须位于项目代码目录之外。仓库里的内置 Skill 是分发模板，安装后使用外部数据目录中的运行时副本。

聊天模型名称、服务地址和 API Key 在「拓展 → 模型」配置。初始化只写入未启用、无凭据的供应商模板，不创建默认模型，也不从环境变量自动生成模型。MCP 服务在「拓展 → 连接器」配置，首次建库后列表为空。

知识库嵌入与 OCR 为开发侧固定服务，不走上述模型配置页面。嵌入四项部署配置经 `core/config.py` 从应用选定的环境配置读取，OCR 使用 `DEEPSEEK_API_KEY`；来源、维度约束与配置摘要见[知识库模型与凭据](design-docs/knowledge-base.md#模型与凭据)。

### 工具池

通过根目录环境配置调整，重启 Web 生效。均为正整数，无需数据库升级。

| 变量 | 默认值 | 作用 |
|---|---|---|
| `MELONCLAW_TOOL_POOL_SIZE` | 16 | 每个角色独立的直出阈值和动态池容量 |
| `MELONCLAW_TOOL_SELECTION_SIZE` | 8 | 单次语义选名上限，受动态池容量约束 |
| `MELONCLAW_TOOL_SELECTION_MAX_REQUESTS` | 4 | 聊天每条业务消息的发现请求预算，后台主子共用整次运行额度 |
| `MELONCLAW_TOOL_SELECTION_TIMEOUT_SECONDS` | 10 | 语义选择超时秒数 |

常驻工具、选库、Skill 披露和目录切换见[工具池设计](design-docs/on-demand-tool-pool.md)。

### Langfuse 追踪

| 环境变量 | 用途与默认值 |
|---|---|
| `LANGFUSE_TRACING_ENABLED` | 默认 false；true 开启，重启 Web 生效 |
| `LANGFUSE_BASE_URL` | 项目所在区域地址；启用时须明确填写，不默认发送到其他区域 |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | 项目凭据；仅写环境配置，不提交、不打印、不透传 Agent Shell |
| `LANGFUSE_TRACING_ENVIRONMENT` | 默认 development；生产部署显式设置 production |
| `MELONCLAW_LANGFUSE_CAPTURE_CONTENT` | 默认 true，上传脱敏文本；false 隐藏输入/输出、模型参数与非白名单元数据，保留业务标识和用量 |

地址示例为 `https://jp.cloud.langfuse.com`。从该区域项目设置取得凭据。安装依赖执行 `uv sync --locked`，启动执行 `uv run melonclaw-web`，已有服务重启即可，无 schema 变化。开关开启但凭据缺失或地址无效时记录安全警告并停用监控；布尔变量格式错误仍按应用配置错误处理。

SDK 异步批量上报，不在每条消息结束时同步 flush。网络故障会丢失监控数据，不能把 trace 当业务账本；业务记录和权限继续以本地数据库为准。SDK 媒体上传被强制关闭，普通文本可能含附件派生内容；最终 exporter 同时处理 OTel 错误状态、异常事件和 links。邮箱、常见大陆手机号、常见凭据与带密码 URL 自动脱敏，但不构成完整的 PII/DLP 检测。需要严格不外发正文时关闭内容采集。详见[监控设计](design-docs/langfuse-tracing.md)。

### DM Skill 的 Shell 配置

若已在外部数据根安装 DM 脚本，通过“拓展 → 环境变量”配置其需要的 `DM_APP_KEY`、`DM_APP_SECRET` 和 `DM_FIXED_INCOME_API_SKILL_DIR`。管理员保存为系统共享，普通用户保存为个人配置。路径需填写实际字面路径，不展开 `${HOME}`；不再通过 `.env` 默认名单或 `MELONCLAW_SHELL_ENV_ALLOWLIST` 透传业务变量。共享变量可被获得它的脚本使用，不提供宿主机安全隔离。

新版本先停服备份，执行 `uv run melonclaw-db-update`；启动受控管理阶段在“拓展 → 环境变量”录入必需共享变量，核对后从 `.env` 删除对应业务配置，再开放聊天。新轮生效，旧轮保留其环境。该配置不安装独立的客户端或 Skill；脚本和依赖仍需按资源管理流程安装。更多限制见[环境变量与准备缓存](design-docs/environment-and-preparation.md)。

## 手动启动

完成首次初始化后，可以在项目根目录的两个终端分别启动前后端，方便直接查看输出。

终端一，启动后端：

```bash
uv run melonclaw-web
```

终端二，启动前端：

```bash
npm --prefix frontend run dev
```

前端默认地址为 [http://127.0.0.1:8001](http://127.0.0.1:8001)，后端为 [http://127.0.0.1:8000](http://127.0.0.1:8000)。停止时在对应终端按 Ctrl+C。

与手动启动不同，`scripts/start.sh` 默认显式使用 `dev`，读取 `.env` 并开启开发身份切换，仅用于本机开发。前端代理和构建配置见[前端开发文档](FRONTEND.md)，服务器目录、升级和备份见[部署文档](deployment.md)。

### Web 内置任务调度

以上执行限制与以下参数均须为正整数。APScheduler 的周期扫描任务只保存在内存，业务任务与计划以数据库为准。

| 环境变量 | 含义 |
|---|---|
| `MELONCLAW_TASK_POLL_SECONDS` | 扫描计划/队列、进度变化保存与取消检查间隔（秒），默认 2；正文未变化不保存 |
| `MELONCLAW_TASK_GLOBAL_CONCURRENCY` | 单执行器全局并发上限，默认 2 |
| `MELONCLAW_TASK_USER_CONCURRENCY` | 每用户并发上限，默认 1 |
| `MELONCLAW_TASK_QUEUE_TIMEOUT_SECONDS` | 排队超时（秒），默认 86400 |
| `MELONCLAW_TASK_CHECKPOINT_RETENTION_DAYS` | 终态任务 Checkpoint 保留天数，默认 30；保留业务结果与聊天 |
| `MELONCLAW_TASK_OPERATION_RETENTION_DAYS` | 完整操作回执保留天数，默认 30；过期拒绝重放，清理仅移除响应，永久保留请求键/摘要以防重复执行 |
| `MELONCLAW_TASK_HISTORY_TIMEOUT_SECONDS` | 后台/追问的历史准备时限（秒），默认 60；追问包含来源读取，超时释放会话锁 |
| `MELONCLAW_TASK_HISTORY_SUMMARY_MAX_CALLS` | 每轮历史摘要最多调用次数，默认 4，同时最多为模型调用预算减 1；超限提前失败，不截断历史 |
| `MELONCLAW_TASK_CLEANUP_INTERVAL_SECONDS` | Checkpoint 与过期操作回执分批清理检查间隔（秒），默认 3600；每类每轮最多 100 条 |

任务调度随 Web 自动启动，不需要额外服务。只支持单实例 Web，第二个执行器无法获得数据库会话锁时拒绝启动；连接池代理必须使用会话模式，不能用事务池模式。`/api/ready` 同时探测 Web 与执行器，登录后的 `/api/tasks/status` 提供 executor 状态。详见[定时任务运维](deployment.md#定时任务上线与运维)。
