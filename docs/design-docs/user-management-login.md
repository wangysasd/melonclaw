# 用户／租户管理与开发登录

状态：已实现。日期：2026-10-06。登录凭证已改为 [JWT 登录](jwt-login.md)；本文保留账户、权限和开发入口。

## 背景与目标

在现有应用中提供最小账户管理和登录入口，保留所有用户都能切换身份的开发便利。不是生产多租户认证系统：仅 profile=dev 时，任何已登录用户均可显式切换为 admin；非 dev 禁用切换接口及入口。

## 数据与权限

- 复用 users 和 tenants，一个用户通过非空 users.tenant_id 属于一个租户；不创建关系表。名称上限 64 字符，ID 为 1～64 位字母、数字、下划线或连字符，首字符必须为字母或数字。ID 创建后不可修改／复用。
- users.password_hash 保存带随机盐的 scrypt 哈希；NULL 表示未设置密码，不能密码登录。tenant_status 为 active/deleted，删除更新状态并释放手机号绑定。created_at/updated_at 记录时间。
- tenants.enabled 控制启停，不提供删除。名称保持唯一。system 和默认普通用户租户 default 不可停用，admin 不可删除或移出租户。
- 登录凭证是无状态 JWT，规则见 [JWT 登录](jwt-login.md)。`auth_sessions` 已退役并从当前结构移除。
- 当前身份来自令牌的 `sub`。修改密码和停用租户不提前作废已签发令牌。删除用户后，该用户的令牌在下一次请求失效。租户停用后业务接口返回 403，会话查询仍可识别用户。
- 系统管理仅当前身份为 system/admin 时开放。仅 profile=dev 时所有用户可以调用显式切换接口进入有效用户，包括 admin；切走后无残留管理员权限。

## 会话操作权限

`GET /api/auth/session` 的 `permissions` 由 `services/accounts.py` 按当前用户生成。下表假设租户启用。每个操作仍在服务端校验身份、资源归属、作用域和必要的事务条件。浏览器提交的权限没有授权效力。

| 操作 | 普通 member | 租户 owner 或 admin | system/admin 且为 owner | system/admin 角色为 member |
|---|---|---|---|---|
| `manage_system` 用户、租户及举报后台 | 否 | 否 | 是 | 是 |
| `moderate_knowledge`、`manage_other_tasks` 系统治理 | 否 | 否 | 是 | 是 |
| `manage_shared_skills`、`manage_shared_mcp` | 否 | 是 | 是 | 否 |
| `manage_global_models`、`manage_providers`、`manage_global_environment` | 否 | 是 | 是 | 否 |
| `switch_user` | 仅 dev | 仅 dev | 仅 dev | 仅 dev |
| `bind_phone` | 短信开启且未绑定 | 短信开启、未绑定且非内置 admin | 否 | 否 |

系统身份由 `core/tenants.py` 按用户 ID 与租户 ID 同时判定。知识库成员权限仍按具体库计算。资源角色不赋予管理其他用户私有资源的权限。停用租户后会话可查，业务权限和切换目录关闭。已删除用户返回 401。切换后用新令牌重新加载会话，忽略旧响应。管理员名录走独立的 `/api/admin/users`。

## 数据与事件流

```text
密码验证或 dev 免密 → 签发 JWT 并写入 localStorage → 服务端解析当前用户
→ 前端加载该用户项目和会话 → 服务端解析其唯一租户 → Agent/Memory 上下文

切换用户 → 服务端另签 JWT，前端替换本地令牌 → 通知同页和其他标签页 → 卸载旧工作区
→ 清除目标用户上次项目／会话选择 → 首页加载新身份
```

已有业务请求中的 user_id 只作“页面仍属于该用户”的断言，必须与令牌里的用户匹配；附件／下载直接从验证后的令牌解析身份。X-Melonclaw-User 同样只是旧页面检测，不是可信身份来源。旧的 MELONCLAW_IDENTITY_HEADER 入口和无密码创建用户接口已移除。

用户更换租户只改 users.tenant_id：项目、会话、文件、个人配置和 User Memory 都留在用户下；Tenant Memory 留在原租户。历史聊天中已出现的租户信息不会被擦除。普通业务 API 不接受 tenant_id 来覆盖运行上下文，只有管理资料接口允许提交目标租户。

Agent 缓存键包含当前租户，换租户后不会命中旧租户实例；MemoryService 继续重新校验归属。不同用户的个人项目不会因同租户自动共享。

## 界面与 API

登录页复用品牌图片，以 14px 为主要字号。默认包含用户 ID、密码和登录按钮。短信和自助注册按服务端开关显示，流程见[短信注册与登录](sms-registration-login.md)。登录表单关闭浏览器自动填充，使用独立字段名，密码字段标记 `new-password`，避免把同源页面保存的模型 URL/API Key 回填为登录凭据。仅根目录 `.env` 小写 `profile=dev` 时显示“免密登录”，后端同时开放入口。空、未配置、DEV 或其他值均关闭。前端读取布尔能力，不读取环境文件。

全局导航底部：当前用户为 admin 时显示“系统管理”，包含用户管理、租户管理和投诉举报。投诉举报的受理与反馈见[投诉举报与反馈](reports.md)。用户创建需 ID、名称、租户、初始密码及再次输入密码确认；编辑不带密码，修改密码单独操作。租户下拉显示名称（ID）。支持搜索、租户筛选、基础分页。租户可修改名称及启用状态，无删除功能。

管理员在用户管理按用户 ID 或验证编号搜索，点击「手机号」中的脱敏尾号可查看绑定时间和已有的自助注册核验详情。已删除账号的原记录可通过「含已删除用户」查阅。留痕和权限见[短信注册与登录](sms-registration-login.md#管理员查阅)。

仅 profile=dev 时所有用户显示用户切换器；有未发送内容时确认。切换失败保留当前页面。头像菜单、聊天界面与开发态用户列表均只显示用户昵称（`user_name_zh`），不拼接租户名称。点击头像菜单的「账号设置」打开弹窗，顶部展示头像、昵称、账号状态、用户 ID 和租户名称，下方分「基本信息」（修改当前账号 `user_name_zh` 昵称，前端限制去除首尾空格后 1～20 字，变化且有效时可保存，即时刷新工作台展示）和「账号安全」（手机号绑定状态、尾号及符合条件时的绑定入口，和独立的「修改密码」表单（须验证原密码，新密码不能与原密码相同）），以及「协议与政策」（在新标签页打开用户协议和隐私政策）；「意见反馈」在列表下方提供「个人信息申请」，打开公开页面 `/privacy#requests`；「登出」删除本地令牌，卸载个人数据并返回登录页。已发出的令牌在过期前仍然有效。失效身份不会自动回退 admin。跨标签页通过 storage 通知刷新，旧请求身份不匹配返回 409。

| API | 用途 |
|---|---|
| GET /api/auth/config | 匿名读取免密、自助注册、短信登录开关，以及公开运营主体和申请邮箱。见[隐私说明](privacy-notice.md) |
| POST /api/auth/login | 用户 ID + 密码，返回 access_token |
| POST /api/auth/register、/api/auth/login/sms、/api/auth/password/reset、/api/auth/sms/challenges | 自助注册、短信登录与手机验证码找回密码，见[短信注册与登录](sms-registration-login.md) |
| POST /api/auth/phone/challenges、/api/auth/phone/bind | 已登录普通用户首次绑定手机号 |
| POST /api/auth/passwordless | 仅 dev，为 admin 签发 access_token |
| GET /api/auth/session | 获取当前有效身份、手机尾号与操作权限，禁止缓存 |
| POST /api/auth/switch | 已登录后为 dev 目标用户另签 access_token |
| POST /api/auth/logout | 无服务端会话可删，不使令牌失效 |
| GET /api/dev/users | 仅 dev 的有效业务用户读取可切换用户。其他环境已登录请求返回 403，不查目录 |
| GET /api/admin/users、POST /api/admin/users | 列表含脱敏注册核验信息。创建用户沿用管理流程 |
| PATCH /api/admin/users/{user_id}、DELETE /api/admin/users/{user_id} | 编辑／软删除用户 |
| POST /api/admin/users/{user_id}/password | 管理员修改指定用户密码 |
| PATCH /api/auth/profile | 已登录用户修改当前身份昵称（`user_name_zh`，1～64 字符） |
| POST /api/auth/password | 已登录用户提供原密码、不同的新密码及确认值；服务端验证后以原密码哈希条件更新 |
| GET /api/admin/tenants、POST /api/admin/tenants | 列表／创建租户 |
| PATCH /api/admin/tenants/{tenant_id} | 修改名称、启停 |

## 失败、并发与安全边界

账户管理走 services/accounts.py 和 repository/accounts.py。新能力不是 Agent 工具，不加入 HITL 或 PTC，也不改变既有工具授权。

普通业务请求在统一 API 依赖中持有 PostgreSQL 共享事务 advisory lock；管理写入尝试非阻塞独占锁，冲突返回 409。该开发版锁是全局粒度，其他用户正在处理请求也可能暂时阻止管理写入，稍后重试即可。此选择避免单机内存锁无法覆盖多进程，但不以高并发管理吞吐为目标。

用户删除、换租户和租户停用还检查 pending/interrupted 的助手消息，防止操作运行中或等待审批／回答的任务。服务端运行准备与身份修改不会竞态穿透。前端切换不取消后台 Agent：SSE 使用有界队列，断开后停止投递但继续消费业务执行，结果仍写数据库；服务关闭才取消后台执行并释放资源。此行为不提供跨服务重启的自动任务恢复。

密码和签名密钥不回显；账户输入校验错误统一返回安全文案。写接口仍校验 Origin / Sec-Fetch-Site。令牌由 `Authorization` 携带，放在 `localStorage`，页面脚本可以读到。登录、切换和管理请求仍只适合受信任的本机开发；LocalShellBackend 不是沙箱。

## 初始化与运行

```bash
uv sync --locked
uv run melonclaw-db-update  # 已有系统：新增用户、租户与登录表结构并保留数据
scripts/start.sh
```

首次上线使用 `uv run melonclaw-db-init`。从本功能之前的版本升级时，停止旧服务后运行 `uv run melonclaw-db-update`，已有用户、租户和业务数据会保留；服务启动本身不执行数据库升级。首次初始化 admin 密码固定为 `admin`，数据库仍保存哈希，直接使用 `admin/admin` 登录。需要修改或找回时可选执行 `uv run melonclaw-admin-password`，交互输入两次、不回显、不接收密码命令参数。密码长度统一为 5～128 字符。重复 db-init 不覆盖账户名称、密码、归属和删除状态。

本机需要免密入口时在 `.env` 设置 `profile=dev` 后重启后端；`.env.example` 默认使用 dev，生产模板使用 prod。无可用模型时依旧提示先配置模型，不自动创建模型。

## 验证

- tests/test_account_api.py：profile 矩阵、认证、全员切换、管理员权限、请求身份断言、跨站拒绝、JWT 生命周期和停用租户后的业务授权。
- tests/test_user_admin.py：密码哈希、输入校验和内置账号保护。
- tests/test_accounts_postgres.py：临时独立 schema 中真实验证 CRUD、锁冲突、挂起任务阻止修改、软删除保留数据、换租户保留项目、密码重置、租户停用与会话、业务授权的联动。
- tests/test_database_updates.py：旧 users/tenants schema 的升级、原有行保留、字段扩长、admin 初始化哈希和重复运行。
- tests/test_background_stream.py：断开订阅不取消执行，服务关闭释放执行。
- frontend/tests/account-login.test.tsx：登录元素、免密能力开关、失败保留输入和身份失效。

真实数据库集成测试需设置 MELONCLAW_TEST_DATABASE_URL（只从环境读取凭据），执行 `uv run pytest -q tests/test_accounts_postgres.py`。测试只创建、清理自己生成的临时 schema，不改 public 数据。无测试连接时默认跳过。检查汇总见[执行计划](../exec-plans/completed/user-management-login.md)。

### 密码确认与开发入口补充

创建用户、本人修改密码和管理员修改密码均提交 password 与 confirm_password，前后端校验一致；无需旧密码。本人入口位于头像菜单的「账号设置」下，服务端仅使用令牌当前用户，不接受目标用户 ID。修改成功后当前令牌仍然有效，页面保持登录。开发切换与免密登录共用 profile=dev 条件，非 dev 接口返回 403。数据库升级脚本为 `20261006_account_management`，由 db-update 事务应用并记入 `melonclaw_schema_updates`。旧库执行 `uv run melonclaw-db-update` 后可保留现有用户、租户和业务数据；新库执行 db-init。JWT 改造不新增升级步骤。

验证结果：`scripts/check.sh` 全部通过（后端测试与 lint、前端 lint／类型检查／测试、文档链接与空白检查）；真实 PostgreSQL 独立临时 schema 生命周期测试通过（1 passed），未修改现有业务数据。


### 知识库账户联动（2026-11-06）

知识库不保存 tenant_id，唯一 owner 的当前 users.tenant_id 决定同租户共享范围。账户换租户保留点名授权，不批量取消作业，也不自动改变库暂停状态；访问和发布继续重验当前权限。删除用户前要求转让或逻辑删除其拥有的知识库，删除时移除相关成员授权并取消相关作业；用户/租户停用取消相关作业并保留授权，普通用户失去访问权，system/admin 仍可访问活动库。锁顺序为用户→库→文档→版本→job，各层按 ID 排序，复用 account_guard。见[知识库授权与账户变化](knowledge-base.md#授权与账户变化)。

## 管理页刷新与公开就绪

`AccountManagement` 每次刷新递增序号，只有最新请求能更新用户、租户、错误提示或 loading；卸载使请求失效。写请求成功后再刷新，旧响应不能覆盖新数据。请求不主动取消，不影响服务器已接受的管理操作。

`GET /api/ready` 无需会话，仅返回 ready 布尔值；读取既有 manager.ready，完成初始化返回 200，初始化中或失败返回 503，设置 no-store。脚本只接受成功状态；公开响应不包含内部错误、配置或凭据，详细状态仍经认证。探测不执行额外数据库查询，不代表模型配置或 MCP 连通。
