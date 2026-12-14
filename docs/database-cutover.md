# 数据库切换、保全演练与回退

默认只做预检。本文不授权切换、清库或重放历史。日常发版参见[部署](deployment.md)，向量依赖参见 [pgvector](../ops/PGVECTOR.md)。操作记录仅含环境代号、版本、计数与结果，备份、原件及配置按含凭据数据保护。

## 选定路径

| 状态 | 动作 | 停止条件 |
|---|---|---|
| 首次空库 | 在明确选定的隔离目录运行 `uv run melonclaw-db-init`，建业务结构、登记全部基线、写入初始化种子并安装框架表 | 非空即停止。初始化中断后核对已提交步骤，保留现场，改用全新目标 |
| 已有库保留历史 | 停写并备份后 `uv run melonclaw-db-update`。按当前 schema 加事务锁，所有未登记步骤、账本和最终业务校验同事务，重复运行无新增步骤 | 未知起点、账本缺口、配置不符、写入未排空或结构漂移，保持停写 |
| 显式开发重建 | 仅经独立授权按下文离线操作，旧版本、原库、原目录原样保留 | 不明环境、目标复用、清单差异、无法证明停写或恢复能力，全部停止 |

Web 启动不会执行上述动作。未登记的历史解析列步骤由 update_runner 在实际 schema 中核对 UUID、可空性、模型外键和索引。历史知识库 DDL 冻结自 b1c9e6f。已验证 e11c1be、b1c9e6f、d1379e0 三个真实结构起点，账本分别到 environment、knowledge、parser_model。不能把缺账本的任意库推定为这些起点。不要手动跳过步骤或重写旧登记。

## 预检和停写窗口

1. 核对批准的来源与目标实例、库、schema、存储卷、运行账号、代码版本、备份位置及受控配置。逐池核对 current_database()、current_schema() 和 search_path。重建目标必须是独立空库且卷与源不重叠，禁止隐式默认连接。测试演练特例只允许在专用测试库中自行创建的不同随机 schema。禁止 public 同名对象遮蔽，检查 CREATE 权限及 vector(1024)。
2. 清点 pg_class、pg_namespace、pg_depend、pg_constraint、pg_index、pg_trigger、pg_sequences、pg_extension、视图依赖、函数、类型、权限及 melonclaw_schema_updates。比对 database/constants.py、schema.py、knowledge_schema.py。未知对象、跨 schema 外键、额外触发器、无效索引、孤儿行均先调查。空目标仅允许已核实的扩展对象。新建业务表应与 BUSINESS_TABLES 完全相符，框架另有六表，账本单列。
3. 关闭入口，先在原版本结束或明确取消聊天、等待中的问题与审批、后台任务、资料导入、OCR 和定时写入。确认失败消息无遗留待恢复 Checkpoint。常规升级先停止新建草稿，消化待审批，等待最后一份未过期 MCP 草稿及未结 Env 草稿过完 24 小时窗口。旧 Skill 草稿按到期策略隔离。拒绝重放跨版本的中断、浏览器队列和未确认请求。
4. 停止 Web、调度和资源 CLI，禁止其他写入账号接入；核对 pg_stat_activity、pg_locks、预备事务，非阻塞申请源表 SHARE 锁验证无写入竞争。来源、目标及所有目录须保持冻结。锁只覆盖其事务，不能代替停写。重建时封闭短信入口直到原限流最长窗口结束或落实同等保护，全部旧挑战作废，配额重新计数。
5. 同一窗口以受控连接执行 pg_dump，另存数据根、工作区、审计、配置和旧发布产物。验证校验和、权限与恢复能力，在隔离副本恢复数据库与目录并验证就绪后才继续。不把命令行连接串、密码、哈希、短信内容或文件正文写入日志。演练中的合成 SQL 替换仅用于已知测试数据，实际备份按原 schema 恢复到独立库。

脱敏预检样例（新建测试基线，不是任意旧库的固定要求）

    mode=preflight source_target_equal=false target_objects=0 blocking_writers=0
    extension=vector dimensions=1024 tables=45 framework=6 ledger_entries=22
    foreign_keys=63 indexes=141 views=1 user_triggers=0 sequences=0
    mismatched_keys=0 mismatched_rows=0 orphans=0 providers_disabled_without_keys=23

## 保留历史的增量切换

- 20261213_01_model_keys 将旧 custom: 前缀按字段转换为 model_key，覆盖消息绑定、模型用量事件、任务定义、运行快照及回执。正文和不可逆请求摘要不变。旧请求不可跨版本改写重试，先查历史确认结果。已完成的 Checkpoint 和 Store 原样保留，不改写二进制。发现非法键或在途运行立即停下。
- 20261213_02_chat_catalog 移除 JWT 不再使用的 auth_sessions，归档有数据的解析模型及库 ID 到 retired_parser_models_20261213，撤销 PUBLIC 权限并检查部署角色授权。此表仅在旧库有解析行时出现，不复制供应商凭据。模型表只留聊天，恢复正数上下文及全局、个人默认唯一性。旧嵌入必须证明是唯一受控系统模型与供应商，无个人或共享凭据，且与 Settings 端点、模型和向量维度对应。无法证明时停止，按原配置恢复或在独立环境从原件重建并复查权限，禁止直接重标向量。升级替换引用、检索视图和索引后删除假行。
- 20261213_03_resource_bindings 只清理到期的敏感草稿，保留 Env 终态记录，增加服务端消息绑定。Env、MCP、Skill 分别保留批量事务、来源与安装审批、文件清单和逐项确认。
- 20261213_04_pending_interactions 创建待交互投影。末条助手消息为 failed、pending 或 interrupted 的历史会话须关注启动对账。不得把待对账标记当作可继续执行的凭证。
- 20261213_05_execution_projection 要求无 pending/interrupted 聊天、waiting/accepted/recovery_required 交互、queued/running 任务运行和 waiting/resuming 待交互。在原版本处置后再升级。每批 64 条按键推进，核验父子关系和任务摘要，历史快照使用确定性 UUIDv5、through=0，回读验证后移除旧列。遇到损坏、孤儿或未排空即保持停服，核实整批事务及账本回滚。不得手改状态绕过。
- 同批发布 Web 与静态资源，刷新所有页面。旧客户端不能继续发送带前缀的值。验证列表、发送、刷新、审批恢复、附件识别、任务执行、模型缺失和越权拒绝。验证向量和关键词检索、引用及跨用户隔离。

## 四表离线重建

仅当明确接受放弃模型与凭据、项目、聊天与交互、记忆、任务及回执、知识库、附件、产物、举报、资源、偏好、草稿、短信挑战与配额时使用。四表不做用户筛选，保留 dep-a、dep-b 等既有租户。保持原手机号 HMAC 配置。只迁移已核对列契约的来源。若需升级来源，先在离线副本完成。

1. 操作员在新目标事务内复用 Database.initialize_empty，显式登记基线。按 tenants → users → user_phones → registration_verifications 顺序以明确的全列清单流式 COPY 导出和导入，使用相同类型及编码。测试同库不同 schema 用 INSERT SELECT。不得对保留四表的半空库调用 db-init。
2. 逐表比较行数、主键集合及全列双向 EXCEPT ALL。跨库时将受保护的同窗口导出流载入独立对账区再比对。校验主键、唯一约束、租户映射、手机号绑定、验证记录和外键孤儿数。包括已删除状态、密码哈希、角色、时间戳与 NULL，任何差异均回滚。核实 system/admin 身份。仅输出差异行数。
3. 提交后仅执行 seed_provider_data，核对无凭据、停用、无默认模型。跳过 seed_demo_data、产物重建和 reindex_skills_from_disk。调用 main_db_init.setup_framework，使用独立 autocommit 池完成并发索引，核实 checkpoint_migrations、checkpoints、checkpoint_blobs、checkpoint_writes、store_migrations、store。核对框架迁移有记录，业务内容和孤儿 blob 均为零。保留 quickstart-research-agent 命名，不迁入旧线程和记忆。
4. 连接目标，校验业务 schema、账本、资源可见性、历史为空、密码及短信登录、用户和租户权限、已删除账号不可用、/api/ready。未验收前保持隔离单进程，禁止开放写入。按下表处置文件。

| 文件 | 归属和处置 |
|---|---|
| skills/shared 与 users | 按系统与个人所有者隔离。仅经逐项核对所有者、摘要、偏好和启停后另行导入；不明来源禁用或隔离 |
| .operations、.snapshots、导入草稿 | 与原数据库和运行版本成套保留。仅在原环境对账，禁止移到新根 |
| 工作区、临时 runtime、附件、产物 | 归原用户、项目或会话，不自动挂载。新工作区独立创建 |
| 知识库原件、派生文件 | 与原库权限、版本、向量绑定保留，按授权单独重导 |
| 审计和配置 | 保留原审计的查询及保留策略，配置在受控位置恢复，禁止复制到源码或日志 |

导入中断时回滚目标事务，从空目标重试。后续框架或磁盘失败则封存不完整目标、重新预检全新目标，禁止清空源或覆盖原目录。开放前失败就成套切回旧代码、静态资源、配置、数据库和目录，再复验。开放后先重新停写，对账新增账户、短信、文件和业务增量并决定回灌或前向修复，不能直接回切吞掉新数据。

## 开发库操作单（需另行授权）

仅在目标、停写和回退演练已获确认后分段执行。用干净终端，PG* 和受限凭据文件只指向已批准源，核对其与开发配置指向同一库。事先指定受保护、未占用的备份路径 DUMP 和独立空库 RESTORE_DATABASE_NAME。记录旧版本、原配置和冻结目录的校验和。下列命令不会自动备份文件，也不能代替上述对账。

```bash
set -eu
umask 077
scripts/shutdown.sh
# 核实停写、冻结并备份目录后
test -n "${PGDATABASE:?}" && test -n "${RESTORE_DATABASE_NAME:?}"
test "$PGDATABASE" != "$RESTORE_DATABASE_NAME"
test ! -e "${DUMP:?}"
pg_dump --format=custom --file="$DUMP"
pg_restore --list "$DUMP" >/dev/null
pg_restore --single-transaction --exit-on-error --dbname="$RESTORE_DATABASE_NAME" "$DUMP"
```

恢复验证通过并完成版本切换后，保留历史路径使用以下步骤。第一次失败即停，第二次应零新增。启动前核对账本、业务结构和框架版本，检查 Web 绑定及外部目录。dev 仅用于可信本地。

```bash
set -eu
unset DATABASE_URL MELONCLAW_TEST_DATABASE_URL
export MELONCLAW_ENV_FILE="$PWD/.env"
uv sync --locked
npm --prefix frontend ci
npm --prefix frontend run build
uv run melonclaw-db-update
uv run melonclaw-db-update
# 人工核验通过后
scripts/start.sh --profile dev
curl --fail --silent --show-error "http://127.0.0.1:${MELONCLAW_PORT:-8000}/api/ready"
```

全新空库用一次 `uv run melonclaw-db-init` 代替升级。四表保全按上节专门流程，没有一键 CLI。回退先 `scripts/shutdown.sh`，将旧发布目录、前端、原配置及冻结目录成套切回。若原库已升级，使用上述 pg_restore 命令在另一个全新目标恢复，核验后将旧版配置指向恢复库。进入旧版目录，清除连接覆盖，重新指定该版本的 MELONCLAW_ENV_FILE，执行 `uv sync --locked`、恢复对应前端依赖、启动并检查就绪。已有新增写入时须先对账。禁止对已升级库直接启动旧版。

## 本机复演

仅在独立核实的专用测试库运行。需要 pgvector、pg_dump、psql 和可建随机 schema 的权限。先在仓库根的独立子 shell 加载环境，禁止开启命令追踪。下面以库名含 test 的 asyncpg 连接为例，解析失败即停止，不能只比较两个 URL 的字符串。每轮还要核实实际库名、public 无业务表、向量类型可用和随机 schema 搜索路径。合成数据测试只销毁自己创建的命名空间。

```bash
(
  set -eu
  set -a && source .env && set +a || exit 1
  uv run --no-sync python - <<'PY'
import os, subprocess, sys, tempfile
from pathlib import Path
from sqlalchemy.engine import make_url
try:
    test = make_url(os.environ["MELONCLAW_TEST_DATABASE_URL"])
    source = make_url(os.environ["DATABASE_URL"])
    safe = (test.drivername == "postgresql+asyncpg" and not test.query
            and "test" in test.database.lower() and source.database
            and test.database != source.database)
except Exception:
    safe = False
if not safe:
    sys.exit("专库隔离检查失败")
env = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR", "LANG") if k in os.environ}
env["DATABASE_URL"] = env["MELONCLAW_TEST_DATABASE_URL"] = os.environ["MELONCLAW_TEST_DATABASE_URL"]
with tempfile.TemporaryDirectory() as root:
    empty = Path(root) / "empty"
    empty.touch()
    env.update(MELONCLAW_ENV_FILE=str(empty), MELONCLAW_DATA_DIR=root + "/data",
               MELONCLAW_WORKSPACE_DIR=root + "/work", UV_NO_ENV_FILE="1",
               MELONCLAW_TEST_LANGFUSE_LIVE="false")
    sys.exit(subprocess.call([sys.executable, "-m", "pytest", "-q", "-ra",
        "tests/test_historical_schema.py", "tests/test_database_updates.py",
        "tests/test_offline_rebuild.py"], env=env))
PY
)
```

预期包含真实升级与重复执行、错误结构和配置回滚、导入中断、写锁拒绝、四表对账、备份恢复、合成密码和模拟短信、两个环境就绪。单库隔离 schema 不证明实际跨库网络、目标卷容量、生产恢复时长或外部服务可用。
