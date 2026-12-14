"""固定审批策略。用户问题与工具审批分别由服务层恢复。"""
from langchain.agents.middleware import InterruptOnConfig

# write_file / edit_file / delete 免逐次审批，仍受文件路径与权限规则约束。
# 此清单由主 Agent 与通用子 Agent 共用，不扩大 Interpreter/PTC 能力。
# knowledge 查询工具每次重验当前用户、本轮选择与ACL，只读且限长，免审批；不进入PTC。
SENSITIVE_TOOL_INTERRUPTS: dict[str, InterruptOnConfig] = {}
SENSITIVE_TOOL_INTERRUPTS["confirm_skill_install"] = InterruptOnConfig(
    allowed_decisions=["approve", "reject"],
    description=(
        "请确认 Skill 的名称、来源、安装范围和启用选项。个人资源仅自己可用；"
        "共享资源启用后对全员开放。只安装时保持停用。"
        "来源与内容摘要将在提交时再次核验；不会执行包内脚本。"
    ),
)
SENSITIVE_TOOL_INTERRUPTS["confirm_skill_batch"] = InterruptOnConfig(
    allowed_decisions=["approve", "reject"],
    description="确认批量技能的逐项新增/更新、来源、范围、内容摘要和启用状态；逐项提交，失败项单独重试，不执行脚本。",
)
# prepare_skill_batch 仅有界下载校验暂存，免审批；confirm_skill_batch 必须审批，均不进 PTC。
SENSITIVE_TOOL_INTERRUPTS["test_mcp_install"] = InterruptOnConfig(
    allowed_decisions=["approve", "reject"],
    description="确认向清单中的 MCP 地址发送连接请求和已提供凭据；仅发现工具，不调用工具。",
)
SENSITIVE_TOOL_INTERRUPTS["confirm_mcp_install"] = InterruptOnConfig(
    allowed_decisions=["approve", "reject"],
    description="确认 MCP 新增/更新操作、目标版本、变更字段、脱敏连接地址、真实范围及工具权限。更新保留省略字段，下一条消息生效；保存不代表连接测试通过。",
)
SENSITIVE_TOOL_INTERRUPTS["confirm_environment_change"] = InterruptOnConfig(
    allowed_decisions=["approve", "reject"],
    description="确认环境变量名称、操作与作用域；系统共享影响所有使用者，个人仅自己。值不回显，下一轮生效。",
)
# prepare_environment_change 仅准备当前真实消息绑定的不可变草稿，无有效配置写入，免审批。
# confirm_environment_change 发布配置必须审批；两工具仅主聊天 Agent 开放，不进入 PTC。
# internet_search 与 web_fetch 基于 DeepSeek Search & Fetch API，仅执行无写入副作用的
# 公开网页搜索与单页 Markdown 读取；web_fetch 校验公网 HTTP(S) URL 并拒绝凭据、本地与内网地址，
# 服务端统一注入 DEEPSEEK_API_KEY 且脱敏错误，因此免逐次审批并允许进入 Interpreter PTC。
# complete_task 仅设置当前无人值守运行的内存完成标志；最终正文成功提交且任务版本
# 未改变时，执行器在同一事务暂停本任务，无外部写权限，不进入 HITL/PTC。
# read_task_history 仅查询当前身份、本任务、本轮已绑定的历史，最多返回 8000 字符；
# 无外部写入，不进入审批清单或 PTC，工具不能指定用户/租户/会话。
# configure_task 在用户明确要求时配置其当前普通会话绑定的任务；仅主 Agent 开放。
# 服务端重新校验用户/租户/真实消息/会话、版本与幂等键，不接受任意目标编号，不立即运行，
# 不扩大后台权限。以当前会话范围的受控写入边界执行，不增加 HITL；不进入子 Agent/PTC。
# prepare_mcp_install 仅暂存受控草稿、不访问远端或发布资源，无需逐次审批。
# MCP 安装、测试与准备均不进入 PTC；测试会发送凭据，安装会写入数据库。
# 已启用且白名单允许的外部 MCP 工具免逐次审批，不动态加入本清单，也不进入 PTC。
# 调用权限由 MCP 配置作用域、启用状态、工具白名单及远端凭据限制；ask_user 不用于批准调用。
# 后台 ls/read_file 仅访问服务端筛选的当前有效 Skill；只读、路径逐层拒绝符号链接，
# 不进入 HITL/PTC。后台 find_tools/list_mcp_tools 仅操作当前授权目录，沿用只读免审批边界；
# 后台 MCP 同样由启用状态与白名单授权，不装配安装/管理/提问工具，不自动批准中断。
# prepare_skill_creation 不进审批：仅在受控 tmp 暂存至多 32 文件/64000 字节，
# 不发布有效资源、不执行代码。正式保存仍由 confirm_skill_install 审批，两者不进 PTC。
# render_ui 仅校验受控 UI Spec 并返回脱敏卡片 artifact，无外部写入、
# 文件/Shell/网络副作用；仅向普通聊天主 Agent 按需开放，免逐次审批，不触发 interrupt()，
# 不替代 ask_user 或敏感动作审批，禁止进入子 Agent、无人值守任务或 PTC。
# TODO(sandbox): 沙箱落地后恢复 execute 审批。过渡期 execute 免审批，
# 仅限本机单用户 127.0.0.1 开发使用；LocalShellBackend 不是安全沙箱。
