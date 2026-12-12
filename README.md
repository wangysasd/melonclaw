<p align="center">
  <img src="frontend/public/assets/brand/melonclaw-readme.webp" alt="MelonClaw Logo" width="360">
</p>

# MelonClaw

MelonClaw 是一款基于 Deep Agents 的开源 AI 助手。你可以在同一个 Web 工作台里让它拆解任务、调用工具、协同多个 Agent，并查看每一步的执行过程。

例如，上传几份销售报表，让助手汇总季度变化、标出异常，再生成一份可以按地区筛选的交互式报告。

[快速启动](#快速启动) · [可选配置](#可选配置) · [常见问题](#常见问题) · [部署与升级](docs/deployment.md)

![MelonClaw 对话与生成网页预览](frontend/public/assets/brand/melonclaw-preview.png)

## 核心特性

- **多步骤任务** — 主 Agent 制订计划，把子任务交给其他 Agent，并汇总结果。
- **项目工作区** — 上传、编辑和预览文件，同一项目的多个会话可以接着处理同一份资料。
- **知识库与长期记忆** — 从导入的文档中检索并引用原文，跨会话保留偏好和重要信息。
- **交互式结果** — 在对话里筛选图表和数据表，或直接预览生成的 HTML 报告。
- **定时任务** — 用自然语言安排周期性工作，在任务会话中查看每次运行结果。
- **模型与扩展** — 按任务切换模型，用 Skill 复用工作流程，通过 MCP 连接外部服务。

## 快速启动

以下步骤适用于本机首次安装。已有数据库请直接看[更新项目](#更新项目)。

### 1. 准备环境

- macOS、Linux 或 Windows 的 WSL，需安装 Bash、`curl` 和 `lsof`。
- Python 3.11+（低于 4.0）、[uv](https://docs.astral.sh/uv/)、Node.js 20.16+ 和 npm。
- PostgreSQL 14+ 和 pgvector。即使暂时只用聊天，初始化数据库也需要该扩展。
- 一个支持工具调用的聊天模型。准备好供应商地址、API Key 和模型 ID，第 6 步在网页中配置。

### 2. 克隆项目并安装依赖

```bash
git clone https://github.com/wangysasd/melonclaw.git
cd melonclaw
uv sync --locked
npm --prefix frontend ci
if [ ! -f .env ]; then cp .env.example .env; fi
```

<a id="配置文件"></a>

### 3. 配置数据库和登录密钥

按 [PostgreSQL 准备指南](docs/postgresql-setup.md) 创建应用账号和空数据库。打开项目根目录的 `.env`，基础聊天只需填写以下两项。

| 变量 | 填写内容 |
| --- | --- |
| `DATABASE_URL` | PostgreSQL 连接地址，格式见 [.env.example](.env.example)。用户名或密码中的特殊字符需做 URL 百分号编码 |
| `MELONCLAW_JWT_SECRET` | 用密码管理器生成至少 32 个字符的随机密钥，用于签发登录令牌 |

不要提交或分享 `.env`。后续命令均在项目根目录执行。

### 4. 启用 pgvector 并初始化空库

本机默认 PostgreSQL 实例可直接运行下面两条命令。脚本只从应用配置读取库名，使用远程数据库、非默认端口或其他管理员账号时，请先按 [pgvector 指南](ops/PGVECTOR.md) 指定连接参数。

```bash
bash ops/setup-pgvector.sh --check
bash ops/setup-pgvector.sh --apply
```

确认目标库已启用扩展后，安装内置技能并初始化空库。

```bash
uv run melonclaw-resources --service-stopped install-builtins --source .data/skills/shared
uv run melonclaw-db-init
```

初始化会创建表、基础配置和管理员账号。可用的聊天模型需要登录后自行添加。

### 5. 启动服务

```bash
scripts/start.sh
```

打开 [http://127.0.0.1:8001](http://127.0.0.1:8001)。后端默认监听 8000 端口。需要停止或重启时，分别运行 `scripts/shutdown.sh` 或 `scripts/restart.sh`。

> 默认使用 `dev` 模式，允许切换身份。Shell 可操作宿主机，请仅在可信的本地环境中使用。对外部署请先阅读 [Linux 部署说明](docs/deployment.md)，仅运行单个 Web 进程。

### 6. 配置模型并完成第一次对话

1. 用初始账号 `admin` 和密码 `admin` 登录，点击左下角头像，在「账号设置」中修改密码。
2. 打开「拓展 → 模型」，填写供应商地址和 API Key，启用供应商，再添加并启用支持工具调用的模型。
3. 新建对话，选择刚添加的模型，发送「请用三句话介绍你能做什么」。收到回复就表示基础聊天已可用。

## 可选配置

| 想使用的功能 | 从哪里开始 |
| --- | --- |
| Skill 与 MCP | 在「拓展 → 技能」或「拓展 → 连接器」中添加，聊天时输入 `/` 选择技能。见[资源管理](docs/design-docs/user-skills-and-mcp.md) |
| 搜索、网页读取、语音、朗读和 OCR | 在 `.env` 设置 `DEEPSEEK_API_KEY` 后重启。留空不影响基础聊天 |
| 知识库 | 按[知识库说明](docs/design-docs/knowledge-base.md) 配置 `KNOWLEDGE_EMBEDDING_*` 并重启，再创建知识库、导入资料，在聊天输入框中选库 |
| 定时任务 | 打开「定时任务」或直接在聊天中说明计划。按北京时间执行，服务需保持运行，错过不补跑。见[定时任务说明](docs/design-docs/task-center.md) |

## 更新项目

等待活动任务结束，停止服务，备份 PostgreSQL、数据目录（默认 `~/.melonclaw/data`）、工作区（默认 `~/.melonclaw/workspaces`）和 `.env`。备份可能包含凭据，请妥善保管。

按[升级与备份说明](docs/deployment.md#升级回滚与备份)更新代码和依赖，确认目标库已[启用 pgvector](ops/PGVECTOR.md)，再运行 `uv run melonclaw-db-update` 并重启。已有库不要执行 `melonclaw-db-init`。

## 常见问题

- **数据库连接失败或提示缺少 vector** — 检查 PostgreSQL 是否运行、`DATABASE_URL` 是否指向正确的库，以及[该库是否已启用扩展](ops/PGVECTOR.md)。
- **没有可用模型** — 聊天模型在页面中配置。检查[供应商和模型](docs/design-docs/custom-models.md)是否都已启用，核对地址、API Key 和模型 ID。
- **页面打不开** — 检查 8000 和 8001 端口是否被占用，或按[手动启动说明](docs/configuration.md#手动启动)分别启动前后端。
- **忘记管理员密码** — 在项目根目录运行 `uv run melonclaw-admin-password`。

## 更多文档

- 使用指南 · [聊天附件](docs/design-docs/chat-attachment-processing.md) · [交互卡片](docs/design-docs/chat-interaction-cards.md) · [项目工作区](docs/design-docs/conversations-and-project-workspaces.md)
- 部署与管理 · [配置说明](docs/configuration.md) · [短信登录](docs/design-docs/sms-registration-login.md) · [安全审计](docs/design-docs/security-audit-log.md) · [文档索引](docs/README.md)

遇到问题可通过[应用内反馈](docs/design-docs/reports.md)或 [GitHub Issues](https://github.com/wangysasd/melonclaw/issues) 提交。请勿附带密码、API Key 或完整数据库连接地址。

## 许可证

本项目采用 [MIT 许可证](LICENSE)。
