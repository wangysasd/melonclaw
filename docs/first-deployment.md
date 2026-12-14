# Ubuntu 首次上线流程与操作说明

参照仓库 Ubuntu 模板，目录、服务账号和域名须与目标环境一致。仅用于空库，[已有部署](deployment.md)按已登记升级保留数据。

## 1. 最终部署结构

| 位置 | 用途 |
|---|---|
| `/opt/melonclaw/` | Git 代码、Python 虚拟环境、前端构建文件、内置 Skill 模板 |
| `/var/lib/melonclaw/data/` | 运行时共享和个人 Skill、导入草稿、操作恢复记录 |
| `/var/lib/melonclaw/workspaces/` | 项目／会话生成文件、附件及解析内容 |
| `/etc/melonclaw/melonclaw.env` | 数据库连接、凭据、目录和运行参数 |
| `/var/log/melonclaw/backend.log` | 后端日志 |
| `/run/melonclaw/` | systemd 管理的临时运行目录 |
| PostgreSQL | 用户、会话、资源索引、Checkpoint、长期 Memory |

访问链路为：生产服务器已绑定 `melonclaw.cn`。浏览器访问 `http://melonclaw.cn` 时 Nginx 301 到同一路径的 HTTPS；`https://melonclaw.cn` 由 Nginx 提供前端静态文件，或将 `/api/` 反向代理到本机后端 8000，再访问 PostgreSQL／持久目录。用户数据独立于代码，后续 git pull 不应覆盖数据目录。

## 2. 取得仓库代码与 GitHub 访问权限

前提：Python、uv、Node.js/npm、Git 已可用，服务器能连接 PostgreSQL。数据库准备见[连接与扩展](postgresql-setup.md)。

在 `/opt` 下克隆，Git 自动创建 `melonclaw` 子目录：

```bash
cd /opt
git clone git@github.com:wangysasd/melonclaw.git
cd /opt/melonclaw
```

`/opt` 需要允许 ubuntu 创建仓库目录，可由管理员预先创建 `/opt/melonclaw` 并交给 ubuntu。代码、虚拟环境应由 ubuntu 维护，不用 sudo 执行 npm 或 uv 安装。

切换 SSH 地址后如遇 `Permission denied (publickey)`，先检查服务器公钥的仓库权限。已有密钥不可覆盖。

```bash
ls ~/.ssh/*.pub
# 仅在没有此密钥时创建；按提示操作
ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519 -C "melonclaw-server"
cat ~/.ssh/id_ed25519.pub
```

将完整公钥加入 GitHub 仓库 **Settings → Deploy keys → Add deploy key**；Title 用 `melonclaw-server`，Key 为 `.pub` 全文，不勾选写权限。私钥 `id_ed25519` 不上传、不粘贴到聊天。首次连接出现主机指纹提示时，应先核对 GitHub 官方指纹。

```bash
ssh -T git@github.com
cd /opt/melonclaw
git remote set-url origin git@github.com:wangysasd/melonclaw.git
git pull --ff-only
```

`ssh -T` 的成功标志是 GitHub 身份验证成功提示，不是获得远程 Shell；GitHub 不提供 Shell。`git pull --ff-only` 只接受快进更新，避免在部署机产生合并提交。

## 3. 安装依赖并构建网页

```bash
cd /opt/melonclaw
uv sync --locked --default-index https://pypi.org/simple
npm --prefix frontend ci
npm --prefix frontend run build
```

- `uv sync` 根据 `uv.lock` 安装后端依赖到 `.venv`；`--locked` 禁止重新解析并改写锁文件。
- `npm --prefix frontend ci` 在 frontend 目录按 package-lock 安装前端依赖。
- `npm --prefix frontend run build` 检查 TypeScript 并构建网页到 `frontend/dist/`，供 Nginx 读取；生产不启动 Vite 开发服务器。

锁文件不一致时先核对所用源与版本。停止发布，不在服务器重新生成锁文件或强制修复依赖。

## 4. 创建外部目录和配置文件

使用现有 ubuntu，不额外创建 melonclaw Linux 账号。以下命令设置数据和配置的访问权限，并避免覆盖已有配置：

```bash
cd /opt/melonclaw
sudo install -d -o ubuntu -g ubuntu -m 0700 \
  /var/lib/melonclaw \
  /var/lib/melonclaw/data \
  /var/lib/melonclaw/workspaces \
  /var/log/melonclaw \
  /etc/melonclaw

if ! sudo test -e /etc/melonclaw/melonclaw.env; then
  sudo install -o ubuntu -g ubuntu -m 0600 \
    ops/melonclaw.env.example /etc/melonclaw/melonclaw.env
fi
sudo nano /etc/melonclaw/melonclaw.env
```

`install -d` 创建目录并设置属主／权限；0700 只允许属主访问，配置 0600 只允许属主读写。Nano 保存是 Ctrl+O、回车，退出是 Ctrl+X。

填写数据库连接和至少 32 个字符的随机 `MELONCLAW_JWT_SECRET`。保留这些非敏感配置：

```dotenv
profile=prod
MELONCLAW_DATA_DIR=/var/lib/melonclaw/data
MELONCLAW_WORKSPACE_DIR=/var/lib/melonclaw/workspaces
MELONCLAW_HOST=127.0.0.1
MELONCLAW_PORT=8000
MELONCLAW_ALLOWED_ORIGINS=https://melonclaw.cn
```

`DATABASE_URL` 必须指向已创建的数据库；不要输出实际连接串或密钥。Origin 是浏览器访问的协议、域名和可选端口，不带路径或结尾 `/`。仅填写此变量不会配置 DNS 或证书。

## 5. 安装内置 Skill 并初始化全新数据库

先按 [PostgreSQL 准备](postgresql-setup.md) 和 [pgvector 指南](../ops/PGVECTOR.md) 确认实际目标为空库、扩展已启用、vector(1024) 可用。显式设置外部环境文件，核对连接目标、生产模式、登录密钥、目录和可信 Origin。保持服务停止。

```bash
cd /opt/melonclaw
export MELONCLAW_ENV_FILE=/etc/melonclaw/melonclaw.env

uv run --locked --default-index https://pypi.org/simple \
  melonclaw-resources --service-stopped install-builtins \
  --source .data/skills/shared

uv run --locked --default-index https://pypi.org/simple \
  melonclaw-db-init
```

第一个命令把仓库内置模板安装到外部数据根。已有同名 Skill 整体跳过。`--service-stopped` 是操作者的停服声明，命令不自动停止服务。

第二个命令创建完整业务表、Checkpoint 和 Memory Store，写入初始账户、供应商模板和资源索引。数据库只索引外部 Skill 运行目录，路径保存为相对路径。服务启动不会自动建表。

这一步用于新库；已有历史数据的部署按版本要求执行 `melonclaw-db-update`，不能为升级清库。非空或中断时保留现场，按[切换手册](database-cutover.md)处理。

## 6. 安装 systemd 服务和日志轮转

```bash
cd /opt/melonclaw
sudo install -m 0644 ops/systemd/melonclaw.service \
  /etc/systemd/system/melonclaw.service
sudo install -m 0644 ops/melonclaw.logrotate \
  /etc/logrotate.d/melonclaw
sudo systemctl daemon-reload
sudo systemctl enable --now melonclaw
```

systemd 是 Linux 的服务管理器。配置文件中 `User=ubuntu`、`Group=ubuntu` 决定运行账号，`WorkingDirectory=/opt/melonclaw` 决定工作目录，`Environment=MELONCLAW_ENV_FILE=...` 告诉后端读取哪个配置文件，`ExecStart=/opt/melonclaw/.venv/bin/melonclaw-web` 指定实际启动入口。

`daemon-reload` 让 systemd 重新读取服务配置；`enable --now` 设置开机启动并立即启动。以后 `sudo systemctl restart melonclaw` 就会按这个文件重启后端，读取更新后的配置。修改 service 文件后还要先 daemon-reload，修改 env 文件只需重启后端。

```bash
sudo systemctl status melonclaw --no-pager
curl -fsS http://127.0.0.1:8000/api/ready
```

确认服务 active (running)，接口返回 `{"ready":true}`。日志模板保存后端文件日志并按策略轮转，实际轮转效果仍需验收。

## 7. 配置 DNS 和网络入口

在域名 DNS 管理平台添加 A 记录：类型 A，主机记录 `@`，值为服务器公网 IPv4。`@` 代表根域名 melonclaw.cn。

```bash
dig +short melonclaw.cn A
dig +short www.melonclaw.cn A
sudo ufw status
```

两个域名都需解析到目标，核对解析结果与控制台地址、UFW 及云安全组。

云安全组入站允许 TCP 80 和 443，公网网站通常来源为 `0.0.0.0/0`。后端绑定本机地址，8000 不对公网开放。如 UFW 已启用，再按该机策略放行 80/443。若配置了 IPv6 AAAA，也应确认它指向可达的正确服务器。

## 8. 准备 HTTPS 证书

在安装站点前核对证书包含两个主机名，文件路径与仓库模板一致。首次安装、DNS 已生效且公网 80 可达并空闲时可执行下列命令。若已有站点占用端口，使用该环境批准的签发方式，不直接停用现有站点。

```bash
sudo apt install -y certbot
sudo certbot certonly --standalone -d melonclaw.cn -d www.melonclaw.cn
```

模板引用 /etc/letsencrypt/live/melonclaw.cn/ 下的 fullchain.pem 和 privkey.pem。限制私钥权限。独立签发时须为后续 Nginx 占用端口的情形配置可用的续期方式，并验证续期和重载。

## 9. 配置 Nginx 提供网页和代理 API

确认 Nginx 已安装并运行。`ops/nginx/melonclaw.conf` 同时包含 HTTP 301 和 HTTPS 站点。当前文件的 `server_name` 包含 `melonclaw.cn` 和 `www.melonclaw.cn`，两个主机名访问同一网站。

证书文件就绪后安装站点。网页根为 `/opt/melonclaw/frontend/dist`，`/api/` 转发到 `127.0.0.1:8000`，并关闭代理缓冲让聊天 SSE 增量及时显示。证书校验与浏览器访问都使用这两个主机名。

`/etc/nginx/sites-available/melonclaw` 是配置文件，不能 cd 进去。启用链接只针对 Nginx 站点文件，与代码目录无软链接的方案不冲突：

```bash
sudo install -m 0644 /opt/melonclaw/ops/nginx/melonclaw.conf \
  /etc/nginx/sites-available/melonclaw
sudo ln -sfn /etc/nginx/sites-available/melonclaw \
  /etc/nginx/sites-enabled/melonclaw
# 仅独占新主机且确认默认链接无其他用途时，停用默认站点。
sudo nginx -t && sudo systemctl reload nginx

curl -sI -H 'Host: melonclaw.cn' http://127.0.0.1/ | head
curl -fsS --resolve melonclaw.cn:443:127.0.0.1 https://melonclaw.cn/api/ready
```

`nginx -t` 检查配置，成功才 reload。本机 HTTP 应返回 301，`Location` 指向 `https://melonclaw.cn/`。带 `--resolve` 的 HTTPS 请求走本机 443，并按域名校验证书，就绪接口返回 `{"ready":true}`。2026-11-18 发现：只新增 melonclaw 链接而保留 `sites-enabled/default` 时，用 IP 或未匹配 Host 访问会命中 Ubuntu 默认站点，显示 “Welcome to nginx!”；安装时一并删除 default 软链接即可，只删链接，`sites-available/default` 配置文件保留。现网站点若仍把 `server_name` 设为公网 IP，或只监听 80 并直接提供页面，用当前仓库文件替换后再 reload。

```bash
curl -sI http://melonclaw.cn | head
curl -fsS https://melonclaw.cn/api/ready
sudo certbot renew --dry-run
```

## 10. 上线验收

逐项验证首页、就绪接口、HTTPS 登录与以下场景，保留脱敏结果。

- 开放公网前由管理员在受控入口登录并修改初始密码。
- 配置模型后正常聊天，验证 SSE 流式回复。
- 上传附件、生成和下载文件；重启后历史记录、文件和 Skill 可用。
- Memory 写入／读取、会话恢复的真实业务验收。
- 公网 HTTP 301、HTTPS API 检查、证书续期 dry-run、日志轮转和服务器重启后的自动启动验证。
- 检查当前锁文件的依赖审计结果并处置已确认漏洞，配置数据库及文件的异机备份并验证恢复。

LocalShellBackend 继承服务账号权限。面向不可信用户开放前必须完成执行隔离及授权。

## 11. 以后升级与排障

以后不重复执行首次建库。Nginx 有变更时，安装仓库中的站点配置并 reload；该文件已包含 HTTP 301 和 HTTPS 站点。升级前记录提交、停服并备份数据库和外部文件；git pull 后同步依赖和构建，按需 db-update，再启动并验收。详细流程及回滚限制见 [部署目录与维护说明](deployment.md)。

常用命令：

```bash
sudo systemctl restart melonclaw
sudo systemctl status melonclaw --no-pager
sudo nginx -t
curl -fsS http://127.0.0.1:8000/api/ready
```

后端日志在 `/var/log/melonclaw/backend.log`；读取、分享日志前检查并脱敏凭据。排障时优先确认外部配置、目录权限、数据库、后端就绪和 Nginx，逐层定位，不通过反复初始化数据库来修复连接问题。
