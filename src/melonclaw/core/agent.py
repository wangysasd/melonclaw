"""MelonClaw 通用助手的组装入口。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from deepagents import create_deep_agent
from deepagents.backends.protocol import BackendProtocol
from deepagents.middleware.subagents import GENERAL_PURPOSE_SUBAGENT
from langchain.agents.middleware.types import AgentMiddleware
from langchain_core.language_models import BaseChatModel
from langgraph.graph.state import CompiledStateGraph

from melonclaw.backend import build_agent_backend
from melonclaw.core.agent_controls import build_agent_controls
from melonclaw.core.chat_model import build_chat_model
from melonclaw.core.config import Settings
from melonclaw.core.genui_catalog import GENUI_TOOL_NAMES
from melonclaw.core.hitl import SENSITIVE_TOOL_INTERRUPTS
from melonclaw.core.interpreter import (
    INTERPRETER_MAX_PTC_CALLS,
    INTERPRETER_PTC_TOOLS,
    build_interpreter_middleware,
)
from melonclaw.core.model_catalog import (
    ResolvedModel,
)
from melonclaw.core.prompts import (
    DATA_RETRY_GUIDANCE,
    FILE_EXECUTION_GUIDANCE,
    KNOWLEDGE_GUIDANCE,
    MCP_EXECUTION_GUIDANCE,
    build_static_system_prompt,
)
from melonclaw.core.task_agent import TaskAgentOptions, build_unattended_agent
from melonclaw.core.tool_catalog import FIND_TOOLS_NAME
from melonclaw.core.user_input import UserInputMiddleware, supports_user_input
from melonclaw.memory import MemoryScopeMiddleware, MemoryService
from melonclaw.middleware import (
    AttachmentHydrationMiddleware,
    AttachmentHydrationProvider,
    FileOperationOrderingMiddleware,
    KnowledgeTurnNoteMiddleware,
    RuntimePromptTailMiddleware,
    SkillFilterMiddleware,
    UserInputGuardMiddleware,
)
from melonclaw.middleware.skill_refresh import (
    SkillRefreshMiddleware,
    StaticSkillsMiddleware,
    build_authorized_skill_tool_resolver,
)
from melonclaw.middleware.task_context import TaskContextMiddleware
from melonclaw.middleware.tool_name_guard import ToolNameGuardMiddleware
from melonclaw.middleware.tool_selection import ToolPoolMiddleware
from melonclaw.middleware.usage_observation import UsageObservationMiddleware
from melonclaw.tool.environment import build_environment_tools
from melonclaw.tool.knowledge import build_knowledge_tools
from melonclaw.tool.mcp_install import McpInstallProvider, build_mcp_install_tools
from melonclaw.tool.skill_install import SkillInstallProvider, build_skill_install_tools
from melonclaw.tool.task_configuration import build_task_configuration_tool
from melonclaw.tool.task_history import build_task_history_tool
from melonclaw.tool.tool_discovery import build_tool_discovery
from melonclaw.tool.tools import (
    MCP_CATALOG_TOOL_NAME,
    McpDiscoveryResult,
    build_agent_tools,
)

TOOL_NAMES_PREVIEW_LIMIT = 12
SUBAGENT_EXCLUDED_TOOLS = frozenset({
    "configure_task",
    "inspect_environment",
    "prepare_environment_change",
    "confirm_environment_change",
    *GENUI_TOOL_NAMES,
})


@dataclass(frozen=True)
class AgentContext:
    """单次 Agent 调用的请求上下文，不写入共享全局状态。"""

    user_id: str
    tenant_id: str
    tenant_name: str
    user_message_id: str = ""
    assistant_message_id: str = ""
    conversation_id: str = ""
    project_id: str = ""
    project_name: str = ""
    workdir_path: str = ""
    agent_id: str = "quickstart-research-agent"
    installation_id: str = "local"
    request_id: str = ""
    run_id: str = ""
    worker_id: str = ""
    tenant_role: str = "member"
    tenant_status: str = "active"
    model_id: str = ""
    model_spec: str = ""
    memory_enabled: bool = False
    memory_admin: bool = False
    knowledge_base_ids: tuple[str, ...] = ()
    knowledge_turn_note: str = ""
    selected_skills: tuple[str, ...] | None = None
    has_environment_draft: bool = False
    has_mcp_draft: bool = False
    knowledge_search_counts: dict[str, int] = field(default_factory=dict)
    attachment_hydration_cache: dict[str, dict[str, Any]] = field(
        default_factory=dict, repr=False, compare=False,
    )
    genui_budget: Any = field(default=None, repr=False, compare=False)


def _tool_name(tool: object) -> str:
    """读取 LangChain BaseTool 或普通可调用工具的名称。"""

    return getattr(tool, "name", getattr(tool, "__name__", type(tool).__name__))


def _format_tool_summary(tools: list[object]) -> str:
    """生成工具总数和有限预览，避免 Tushare 全量工具刷满日志。"""

    names = [_tool_name(tool) for tool in tools]
    if len(names) <= TOOL_NAMES_PREVIEW_LIMIT:
        return ", ".join(names)
    preview = ", ".join(names[:TOOL_NAMES_PREVIEW_LIMIT])
    return f"{len(names)} 个（前 {TOOL_NAMES_PREVIEW_LIMIT} 个：{preview}，...）"


def _build_tool_selector_middleware(
    model: BaseChatModel,
    tools: list[object],
    settings: Settings,
) -> ToolPoolMiddleware:
    """组装官方选择器的按需生命周期，仅索引已授权的应用工具。"""

    return ToolPoolMiddleware(
        model=model,
        catalog_tools=[
            tool
            for tool in tools
            if _tool_name(tool) not in {
                FIND_TOOLS_NAME,
                MCP_CATALOG_TOOL_NAME,
                "internet_search",
                "web_fetch",
            }
        ],
        pool_size=settings.tool_pool_size,
        selection_size=settings.tool_selection_size,
        max_requests=settings.tool_selection_max_requests,
        timeout_seconds=settings.tool_selection_timeout_seconds,
    )


async def build_research_agent(
    settings: Settings,
    *,
    checkpointer: Any | None = None,
    workspace_dir: Path,
    model: ResolvedModel,
    runtime_backend: BackendProtocol | None = None,
    memory_service: MemoryService | None = None,
    attachment_hydration_provider: AttachmentHydrationProvider | None = None,
    skill_install_provider: SkillInstallProvider | None = None,
    mcp_install_provider: McpInstallProvider | None = None,
    task_history_provider: Any | None = None,
    environment_provider: Any | None = None,
    environment: dict[str, str] | None = None,
    task_configuration_provider: Any | None = None,
    knowledge_provider: Any | None = None,
    client_capabilities: object = None,
    mcp_servers: dict[str, dict[str, Any]] | None = None,
    mcp_tool_allowlists: dict[str, tuple[str, ...]] | None = None,
    mcp_discovery: McpDiscoveryResult | None = None,
    skill_dirs: tuple[tuple[str, Path], ...] = (),
    immutable_skills: bool = False,
    unattended: TaskAgentOptions | None = None,
) -> CompiledStateGraph:
    """异步发现工具并构建绑定到指定工作区的通用助手。

    Deep Agents 自带文件系统和 task/subagent 能力；这里注入模型、DeepSeek
    搜索与网页读取、自定义工具、可选 MCP 工具、通用助手提示词和统一的本地文件后端。

    ``client_capabilities`` 是浏览器声明的能力清单。只有声明 ``user_input_v1``
    的客户端才会拿到 ``ask_user``：旧客户端渲染不出问题卡片，注入只会让它收到
    一张自己看不懂的卡片，进而把会话挂死。
    """

    if checkpointer is None:
        raise RuntimeError(
            "必须传入 PostgreSQL Checkpointer；请先运行 melonclaw-db-init。"
        )

    if unattended is not None:
        if any((runtime_backend, memory_service, attachment_hydration_provider,
                skill_install_provider, mcp_install_provider, task_history_provider,
                task_configuration_provider, knowledge_provider, environment_provider, environment, client_capabilities,
                mcp_servers, mcp_tool_allowlists, mcp_discovery, skill_dirs, immutable_skills)):
            raise ValueError("无人值守执行不能混入普通聊天的能力或工作区挂载。")
        return await build_unattended_agent(
            settings, model=model, checkpointer=checkpointer, options=unattended,
            context_schema=AgentContext,
        )

    workspace_dir.mkdir(parents=True, exist_ok=True)
    resolved_model = model
    settings.summary_trigger_tokens(resolved_model.context_window)
    chat_model: BaseChatModel = build_chat_model(resolved_model, output_reserve=settings.agent_output_reserve)
    tools = await build_agent_tools(
        settings,
        mcp_servers=mcp_servers,
        mcp_tool_allowlists=mcp_tool_allowlists,
        mcp_discovery=mcp_discovery,
    )
    if skill_install_provider is not None:
        tools.extend(build_skill_install_tools(skill_install_provider))
    if mcp_install_provider is not None:
        tools.extend(build_mcp_install_tools(mcp_install_provider))
    if environment_provider is not None:
        tools.extend(build_environment_tools(environment_provider))
    if task_history_provider is not None:
        tools.append(build_task_history_tool(task_history_provider))
    if task_configuration_provider is not None:
        tools.append(build_task_configuration_tool(task_configuration_provider))
    if knowledge_provider is not None:
        tools.extend(build_knowledge_tools(knowledge_provider))
    resolved_mcp_servers = mcp_servers or {}
    user_input_enabled = supports_user_input(client_capabilities)
    tools.append(build_tool_discovery(settings.tool_selection_max_requests))
    tool_selector = _build_tool_selector_middleware(chat_model, tools, settings)
    interpreter = (
        build_interpreter_middleware()
        if settings.agent_interpreter_enabled
        else None
    )
    backend, skill_sources, skill_permissions = build_agent_backend(
        workspace_dir,
        default_backend=runtime_backend,
        memory_store=memory_service.store if memory_service is not None else None,
        installation_id=(
            memory_service.installation_id
            if memory_service is not None
            else "local"
        ),
        agent_id=(
            memory_service.agent_id
            if memory_service is not None
            else "quickstart-research-agent"
        ),
        skill_dirs=skill_dirs,
        environment=environment,
    )
    print(
        "运行时后端: CompositeBackend（默认虚拟根目录: "
        f"{workspace_dir}；Skill 路由: "
        f"{', '.join(skill_sources) if skill_sources else '无'}）"
    )
    if skill_sources:
        print(f"已启用 Agent Skill: {', '.join(skill_sources)}")
    if interpreter is not None:
        print(
            "已启用 QuickJS Interpreter: eval（thread 模式；PTC 只读工具: "
            f"{', '.join(INTERPRETER_PTC_TOOLS)}；每次 eval 最多 "
            f"{INTERPRETER_MAX_PTC_CALLS} 次 PTC 调用）"
        )
    if resolved_mcp_servers:
        server_names = ", ".join(sorted(resolved_mcp_servers))
        print(f"已启用 MCP 服务: {server_names}")
        print(f"已注入 Agent 工具: {_format_tool_summary(tools)}")
        print(
            "会话业务工具池上限: "
            f"{settings.tool_pool_size}"
        )
        print("动态工具选择器: ToolPoolMiddleware")

    main_skill_tool_resolver = build_authorized_skill_tool_resolver(
        tool_selector.catalog_tools
    )
    subagent_tools = [
        tool for tool in tools if _tool_name(tool) not in SUBAGENT_EXCLUDED_TOOLS
    ]
    subagent_tool_selector = _build_tool_selector_middleware(
        chat_model, subagent_tools, settings
    )
    subagent_skill_tool_resolver = build_authorized_skill_tool_resolver(
        subagent_tool_selector.catalog_tools,
        allowed_names={_tool_name(tool) for tool in subagent_tools},
    )

    middleware: list[AgentMiddleware] = [
        KnowledgeTurnNoteMiddleware(),
        ToolNameGuardMiddleware(),
        tool_selector,
        SkillRefreshMiddleware(backend, skill_sources, cache_snapshot=immutable_skills),
        SkillFilterMiddleware(),
        *(
            [
                StaticSkillsMiddleware(
                    backend=backend,
                    sources=skill_sources,
                    tools=main_skill_tool_resolver,
                )
            ]
            if skill_sources
            else []
        ),
        # 提问工具和它的批次护栏必须成对出现：有工具没护栏，模型就能把
        # ask_user 和副作用工具放在同一批里执行。
        *([UserInputMiddleware(), UserInputGuardMiddleware()] if user_input_enabled else []),
        FileOperationOrderingMiddleware(),
        *([] if interpreter is None else [interpreter]),
        RuntimePromptTailMiddleware(resolved_mcp_servers),
    ]
    if memory_service is not None:
        # 长期 Memory 按用户变化且可能随时写入，放在静态解释器提示之后以保住前缀缓存。
        middleware.append(MemoryScopeMiddleware(memory_service))
        print("已启用 Global/Tenant/User Memory（Store 持久化，主 Agent 受控工具）")
    if attachment_hydration_provider is not None:
        middleware.insert(0, AttachmentHydrationMiddleware(
            attachment_hydration_provider, model_supports_image="image" in model.input_modalities,
        ))

    if task_history_provider is not None:
        middleware.insert(0, TaskContextMiddleware(task_history_provider))

    middleware = [*build_agent_controls(
        chat_model, backend, settings, context_window=resolved_model.context_window,
        tool_pool=tool_selector,
        allow_compact_tool=settings.agent_compact_tool_enabled,
    ), *middleware]
    middleware = [m for m in middleware if not isinstance(m, UsageObservationMiddleware)] + [
        m for m in middleware if isinstance(m, UsageObservationMiddleware)
    ]
    child_controls = build_agent_controls(
        chat_model, backend, settings, context_window=resolved_model.context_window,
        scope="subagent", tool_pool=subagent_tool_selector,
    )
    child_middleware = [
        m for m in child_controls if not isinstance(m, UsageObservationMiddleware)
    ] + [
        subagent_tool_selector,
        SkillFilterMiddleware(),
        *(
            [
                StaticSkillsMiddleware(
                    backend=backend,
                    sources=skill_sources,
                    tools=subagent_skill_tool_resolver,
                )
            ]
            if skill_sources
            else []
        ),
        *[m for m in child_controls if isinstance(m, UsageObservationMiddleware)],
    ]
    agent = create_deep_agent(
        name="quickstart-research-agent",
        model=chat_model,
        tools=tools,
        middleware=middleware,
        subagents=[{
            **GENERAL_PURPOSE_SUBAGENT,
            "tools": subagent_tools,
            "middleware": child_middleware,
            "skills": None,
            "system_prompt": GENERAL_PURPOSE_SUBAGENT["system_prompt"] + (
                "\n优先使用当前工具；缺少能力时调用 find_tools 描述具体需求，在本次请求的下一次模型调用中检查新增工具并继续执行。读取单页优先直接调用 web_fetch。"
                f"\n{MCP_EXECUTION_GUIDANCE}"
                f"\n{FILE_EXECUTION_GUIDANCE}"
                f"\n{DATA_RETRY_GUIDANCE}"
                f"\n{KNOWLEDGE_GUIDANCE}"
            ),
        }],
        backend=backend,
        skills=None,
        permissions=skill_permissions or None,
        system_prompt=build_static_system_prompt(
            memory_enabled=memory_service is not None,
            interpreter_enabled=settings.agent_interpreter_enabled,
        ),
        context_schema=AgentContext,
        checkpointer=checkpointer,
        store=memory_service.store if memory_service is not None else None,
        interrupt_on=SENSITIVE_TOOL_INTERRUPTS,
    )

    agent.melonclaw_usage_enabled = settings.agent_usage_enabled
    agent.melonclaw_mcp_failed = any(
        getattr(tool, "metadata", None) and tool.metadata.get("mcp_transient_failures")
        for tool in tools
    )
    return agent
