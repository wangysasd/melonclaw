<p align="center">
  <img src="frontend/public/assets/brand/melonclaw-readme.webp" alt="MelonClaw Logo" width="360">
</p>

# MelonClaw

MelonClaw 是基于 Deep Agents 的通用 AI 助手，在一个 Web 界面中完成对话、资料研究、文件处理和多步骤任务。

![MelonClaw 对话与生成网页预览](frontend/public/assets/brand/melonclaw-preview.png)

## 功能

- **多步骤任务**：调用工具和子 Agent 完成资料研究和报告撰写，并可查看执行过程。
- **文件与项目**：上传资料、生成并预览文件；同一项目的会话共享工作区。
- **模型与扩展**：自行配置模型；用 Skill 复用流程，用 MCP 连接外部服务。
- **知识库**：导入资料并在对话中检索。权限、导入和检索见[知识库设计](docs/design-docs/knowledge-base.md)。
- **长期记忆**：跨会话保留信息。
- **定时任务**：用对话或表单设置计划，在固定会话查看任务要求和运行结果。
- **意见反馈**：登录页和登录后头像菜单都提供统一入口，可提交问题、建议、投诉或举报并查询进度。管理员在系统管理中处理。见[投诉举报](docs/design-docs/reports.md)。

## 快速启动

以下命令均在项目根目录执行。需要人填写的是数据库连接、至少 32 个字符的随机 `MELONCLAW_JWT_SECRET`，以及登录后的模型地址和 API Key。令牌有效期留空时为 1000 小时。已有部署升级到 JWT 版本前，先在服务实际读取的环境文件配置该密钥。其余配置有默认值，留空可以启动。

### 环境

- Python 3.11+（低于 4.0）与 [uv](https://docs.astral.sh/uv/)。
- Node.js 20.16+ 与 npm。
- PostgreSQL 14+。知识库需要 pgvector，见 [pgvector 安装与升级指南](ops/PGVECTOR.md)。
- macOS / Linux；Windows 使用 WSL。启动脚本需要 Bash、`curl`、`lsof`。

### 安装

```bash
git clone https://github.com/wangysasd/melonclaw.git
cd melonclaw
uv sync --locked
npm --prefix frontend ci
if [ ! -f .env ]; then cp .env.example .env; fi
```

### 配置文件

1. 按 [PostgreSQL 准备指南](docs/postgresql-setup.md) 创建账号和数据库。
2. 在 `.env` 填写连接地址。用户名或密码含特殊字符时做 URL 百分号编码。不要提交或公开连接串。

```dotenv
DATABASE_URL=postgresql+asyncpg://<用户>:<密码>@<主机>:<端口>/<数据库名>
```

3. 在该库启用 pgvector，然后再初始化。扩展文件、权限和已有库升级见 [pgvector 指南](ops/PGVECTOR.md)。

```bash
bash ops/setup-pgvector.sh --check
bash ops/setup-pgvector.sh --apply
```

本机还没有扩展文件时，把第二条换成 `bash ops/setup-pgvector.sh --apply --install`。

`DEEPSEEK_API_KEY` 可留空。留空时聊天可以启动；搜索、网页读取、语音、朗读，以及 PDF、Office、图片的 OCR 不可用。其余项见 [.env.example](.env.example) 和[配置说明](docs/configuration.md)。

### 初始化

只在空库上执行。这两条命令不会清库，也不会创建可用模型。

```bash
uv run melonclaw-resources --service-stopped install-builtins --source .data/skills/shared
uv run melonclaw-db-init
```

资源命令只安装缺失的内置 Skill。初始化创建表结构、基础配置和管理员 `admin`，初始密码为 `admin`。已有数据见[更新项目](#更新项目)。服务启动不会建表或升级。

### 启动

```bash
scripts/start.sh      # 启动前后端
scripts/shutdown.sh   # 关闭
scripts/restart.sh    # 重启
```

打开 [http://127.0.0.1:8001](http://127.0.0.1:8001)。后端为 [http://127.0.0.1:8000](http://127.0.0.1:8000)。

脚本使用 `dev` 模式并读取 `.env`。分开启动见[手动启动](docs/configuration.md#手动启动)。

### 确认能对话

1. 用 `admin` / `admin` 登录，并修改初始密码。
2. 打开「拓展 → 模型」，填写供应商地址和 API Key，启用供应商，再添加并启用支持工具调用的模型。Anthropic 选择 Messages API，Base URL 填服务根地址或网关前缀。模型列表端点留空时自动追加 `/v1/models`。
3. 新建对话，选择该模型，发送「介绍一下你能做什么」。收到回复即表示主链路可用。

聊天模型不从环境变量读取，必须在页面配置。手动添加聊天模型时，可在创建前点击「测试链接」测试模型 ID。该操作发送一次简短文本请求，可能产生少量费用；成功不代表图片或工具调用可用。

### 在聊天中使用图表和交互卡片

可以请助手用图表、数据表、文本差异或交互式卡片展示结果。例如要求按地区/季度筛选销售额并添加进一步分析按钮。回复里的卡片配置与初始状态随消息保存，刷新后可重新加载并继续本地筛选；临时调整的筛选选项与页签仅保留在当前浏览会话中，点击提交会把当前条件作为新一轮消息发给助手。

也可以请助手生成费用计算器，按规格、数量和备份开关实时计算月费。切换配置只在浏览器本地重算，点击提交才将选中的配置发给助手。

历史卡片仍能切换页签和筛选，只有最新已完成回复中的卡片可提交。断线后可重试同一次提交。刷新后若结果仍待确认，点击「重新同步会话，核对结果」查看进度，无需重复发送。

点击用户消息气泡外侧右下方的「复制」，即可复制气泡里显示的文字。

卡片配置声明式数据集时，切换筛选控件与页签会在浏览器本地即时更新图表和明细表；点击带有提交动作的按钮会把当前表单条件作为新一轮消息提交给助手，同时保留当前筛选选项。手机上可在宽表内部左右滑动查看其余列。文件、图片和 HTML 报告继续通过 Markdown 链接或图片交付。

## 数据保存位置

- **PostgreSQL**：会话、长期记忆、模型等业务配置。
- **数据目录**：Skill、知识库原件，默认 `~/.melonclaw/data`。
- **工作区**：会话与项目文件，默认 `~/.melonclaw/workspaces`。

备份这三处。改目录见[配置说明](docs/configuration.md)。

## 按需扩展

| 功能 | 配置方式 |
|---|---|
| 模型 | 「拓展 → 模型」。见[模型目录](docs/design-docs/custom-models.md) |
| Skill | 「拓展 → 技能」，或在聊天中请求安装并审批 |
| MCP | 「拓展 → 连接器」。首次建库后列表为空 |
| 环境变量 | 「拓展 → 环境变量」 |

侧栏「系统状态」中的模型列表只显示当前可用模型；可用状态不代表已完成连接检测。
| 定时任务 | 「定时任务」页面，或在聊天中说明。服务需保持运行，使用北京时间；错过不补跑。结束任务后保留历史且不能恢复；系统管理员可结束或删除任意任务 |
| 搜索、语音、朗读、OCR | 在 `.env` 设置 `DEEPSEEK_API_KEY` 后重启。联网搜索可在聊天中指定网页发布日期范围。未设置不影响聊天启动 |
| QuickJS 解释器（PTC） | 默认关闭。如需在对话中启用 `eval` 沙箱与只读联网 PTC，在 `.env` 设置 `MELONCLAW_AGENT_INTERPRETER_ENABLED=true` 后重启后端 |
| 知识库 | 页面创建。系统管理员可停用、恢复或删除整库，并查看某个库的操作记录。导入、权限和检索见[知识库设计](docs/design-docs/knowledge-base.md)。已有库执行 `uv run melonclaw-db-update` |
| 开始聊天 | 打开空会话，在居中的输入框直接输入消息。输入 `/` 可选择技能，从输入框底部加号旁的知识库入口可为本轮选库 |
| 手机端浏览 | 左侧导航可打开会话与工作台。窄屏下，知识库、定时任务和用户／租户管理按条目展示字段和操作 |
| 聊天附件 | 见[附件处理](docs/design-docs/chat-attachment-processing.md) |
| 修改昵称或密码 | 点击左下角头像菜单中的「账号设置」，在弹窗内查看账号、手机号绑定与租户信息，并分别保存昵称或密码 |
| 调用监控 | 见 [Langfuse 配置](docs/configuration.md#langfuse-追踪) |
| 短信注册、登录与找回密码 | 默认关闭。开启后支持自助注册、短信登录、首次绑号和手机验证码忘记密码重置；新注册用户加入固定的普通用户租户，并沿用同租户知识库和租户记忆共享规则；启用方式、变量和真实短信联调见[短信注册与登录](docs/design-docs/sms-registration-login.md) |
| 注册核验记录 | 「系统管理 → 用户管理」按用户 ID 或验证编号搜索，点击「手机号」中的脱敏尾号查看绑定信息及已有注册核验记录；查找已删除账号时勾选「含已删除用户」；升级后删除的账号保留脱敏尾号，升级前已删除账号的缺失尾号无法自动恢复 |

## 更新项目

先等活动任务结束，停止服务，备份数据库、数据目录、工作区和 `.env`。升级前按 [pgvector 升级说明](ops/PGVECTOR.md#3-已有部署升级生产) 在目标库启用扩展。`melonclaw-db-update` 会创建尚不存在的知识库表。

已有库通过同一命令应用 `20261126_registration_verification`、`20261128_sms_reset_password`、`20261129_default_tenant` 等增量升级。升级保留已有账户和手机号绑定，留痕从升级后的自助注册开始。

```bash
scripts/shutdown.sh
git pull --ff-only
uv sync --locked
npm --prefix frontend ci
uv run melonclaw-db-update
scripts/start.sh
```

不要用 `melonclaw-db-init` 代替升级。服务器部署见 [Linux 部署说明](docs/deployment.md)。


登录页底部显示工信部备案号“京ICP备2026082777号-1”，点击可打开工信部备案系统；登录后的工作区不展示。

## 安全边界

- 只支持单实例、单 Web 进程。
- `dev` 模式的身份切换只用于本机开发。
- Shell 不是安全沙箱，不要向不可信用户开放宿主机执行。
- 数据库和备份可能含凭据。
- 登录、发消息和其他写操作追加到数据目录的 `audit/`，至少保留 184 天，覆盖任意连续六个自然月。口令、验证码、完整手机号和令牌不写入该日志。生产环境要更新 Nginx 并重载，日志里的来源才是访问者地址。写入失败不改变业务结果。要让安全负责人收到告警，须配置接收地址并用测试接收端确认送达，见[安全审计日志](docs/design-docs/security-audit-log.md)。正式部署的自评验证和协查流程见[安全自评与监管协查](docs/design-docs/security-assessment-operations.md)。
- 短信验证默认关闭。未配置或云服务失败时，已有账号仍用密码登录。启用 dev 免密时，入口位于密码登录按钮下方。开放自助注册前，先关闭 dev 免密和身份切换。

## 常见问题

- **修改密码**：账号设置中需要输入原密码；忘记密码时可使用已启用的短信找回功能或联系管理员重置。
- **忘记管理员密码**：`uv run melonclaw-admin-password`
- **页面显示「服务暂不可用」**：稍后点击「重新连接」。若持续出现，请确认 Web 服务已启动且反向代理能访问后端。
- **数据库连接失败**：确认 PostgreSQL 已启动，并检查 `DATABASE_URL`、库是否存在、账号权限。见[准备指南](docs/postgresql-setup.md)。
- **初始化报 vector / pgvector**：先在目标库启用扩展，再执行初始化。见 [pgvector 指南](ops/PGVECTOR.md)。
- **没有可用模型**：在「拓展 → 模型」检查供应商和模型是否启用，以及地址、API Key。
- **端口被占用**：先 `scripts/shutdown.sh`；仍占用则检查 8000 和 8001。

反馈请到 [GitHub Issues](https://github.com/wangysasd/melonclaw/issues)。不要附带密码、API Key 或完整数据库连接地址。

## 许可证

本项目采用 [MIT 许可证](LICENSE)。

模型供应商编辑时，切换 Provider Type 会为已核实的内置供应商填入对应 Base URL；未确认 Anthropic 地址的内置供应商禁用该协议选项，手动供应商保留原值。Models Endpoint 仅用于获取模型列表，切换协议后请检查是否适用。
