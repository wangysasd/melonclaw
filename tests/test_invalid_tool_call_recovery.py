"""验证 InvalidToolCallRecoveryMiddleware 在真实 Agent 图中恢复畸形工具调用。"""

from __future__ import annotations

import asyncio
import json

from langchain.agents import create_agent
from langchain.agents.middleware import ModelCallLimitMiddleware
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from melonclaw.core.agent_context import AgentContext
from melonclaw.core.genui_budget import GenUIMessageBudget
from melonclaw.core.tool_redaction import ToolResultRedactionMiddleware
from melonclaw.middleware.genui_budget import GenUIAttemptBudgetMiddleware
from melonclaw.middleware.invalid_tool_call_recovery import (
    InvalidToolCallRecoveryMiddleware,
)
from melonclaw.output.assistant_steps import AssistantStepAccumulator
from melonclaw.output.events import iter_research_events
from melonclaw.tool.genui import build_genui_tools


class CapturingModel(FakeMessagesListChatModel):
    calls: int = 0
    seen_messages: list[list[object]] = []

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, *args, **kwargs):
        self.calls += 1
        self.seen_messages.append(list(messages))
        return super()._generate(messages, *args, **kwargs)


def _valid_render_ui_args() -> dict:
    return {
        "title": "Nginx 超时配置改动评审",
        "root": "root_stack",
        "elements": {
            "root_stack": {
                "type": "Stack",
                "props": {"direction": "vertical", "gap": "md"},
                "children": ["risk_alert"],
            },
            "risk_alert": {
                "type": "Alert",
                "props": {
                    "type": "warning",
                    "title": "长连接释放风险",
                    "message": "长连接释放变慢可能导致 fd 占用上升。",
                },
            },
        },
    }


def test_render_ui_invalid_json_recovers_and_succeeds():
    valid_args = _valid_render_ui_args()
    truncated_json = json.dumps(valid_args, ensure_ascii=False)[:-1]  # 模拟缺少末尾闭合 }

    model = CapturingModel(
        responses=[
            AIMessage(
                content=[{"type": "reasoning", "reasoning": "Let me call render_ui."}],
                invalid_tool_calls=[
                    {
                        "name": "render_ui",
                        "id": "call_bad_json",
                        "args": truncated_json,
                        "error": "Failed to parse tool call arguments as JSON",
                    }
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "render_ui",
                        "id": "call_good_json",
                        "args": valid_args,
                    }
                ],
            ),
            AIMessage(content="已完成 Nginx 超时配置改动评审卡片。"),
        ]
    )
    budget = GenUIMessageBudget(assistant_message_id="asst-1", user_message_id="user-1")
    tools = build_genui_tools()
    agent = create_agent(
        model,
        tools=tools,
        middleware=[
            InvalidToolCallRecoveryMiddleware(),
            ModelCallLimitMiddleware(thread_limit=10, exit_behavior="error"),
            ToolResultRedactionMiddleware(),
            GenUIAttemptBudgetMiddleware(),
        ],
        checkpointer=InMemorySaver(),
    )

    async def run():
        projector = AssistantStepAccumulator(message_id="asst-1", run_id="run-1")
        ctx = AgentContext(
            user_id="admin",
            tenant_id="tenant-1",
            tenant_name="默认租户",
            user_message_id="user-1",
            assistant_message_id="asst-1",
            genui_budget=budget,
        )
        events = []
        async for event in iter_research_events(
            agent,
            {"messages": [{"id": "user-1", "role": "user", "content": "生成评审卡片"}]},
            {"configurable": {"thread_id": "t-recover"}},
            context=ctx,
            assistant_message_id="asst-1",
            run_id="run-1",
            projector=projector,
        ):
            events.append(event)
        return projector, events

    projector, _ = asyncio.run(run())
    assert model.calls == 3
    # 第二次模型调用必须看到注入的错误 ToolMessage
    second_turn_msgs = model.seen_messages[1]
    error_msgs = [m for m in second_turn_msgs if isinstance(m, ToolMessage) and m.tool_call_id == "call_bad_json"]
    assert len(error_msgs) == 1
    assert error_msgs[0].status == "error"
    assert "GENUI_INVALID_JSON" in str(error_msgs[0].content)
    # 两次调用（1 次畸形 JSON + 1 次成功）均计入 GenUI 尝试次数
    assert len(budget._attempts.get("user-1", ())) == 2
    specs = projector.ui_specs
    assert len(specs) == 1
    assert specs[0]["title"] == "Nginx 超时配置改动评审"


def test_invalid_render_ui_counts_against_genui_attempt_limit_and_redacts_secret():
    secret = "melonclaw-secret-token-99887766"
    model = CapturingModel(
        responses=[
            AIMessage(
                content="",
                invalid_tool_calls=[
                    {
                        "name": "render_ui",
                        "id": "call_secret_bad",
                        "args": f'{{"title":"{secret}"',
                        "error": "Failed to parse tool call arguments as JSON",
                    }
                ],
            ),
            AIMessage(
                content="",
                invalid_tool_calls=[
                    {
                        "name": "render_ui",
                        "id": "call_over_limit",
                        "args": '{"title":"x"',
                        "error": "Failed to parse tool call arguments as JSON",
                    }
                ],
            ),
            AIMessage(content="已改为普通 Markdown 交付。"),
        ]
    )
    budget = GenUIMessageBudget(
        assistant_message_id="asst-2",
        user_message_id="user-2",
        max_attempts=1,
    )
    agent = create_agent(
        model,
        tools=build_genui_tools(known_secrets=[secret]),
        middleware=[
            InvalidToolCallRecoveryMiddleware(),
            ToolResultRedactionMiddleware(known_secrets=[secret]),
            GenUIAttemptBudgetMiddleware(max_attempts=1),
        ],
    )
    ctx = AgentContext(
        user_id="admin",
        tenant_id="tenant-2",
        tenant_name="默认租户",
        user_message_id="user-2",
        assistant_message_id="asst-2",
        genui_budget=budget,
    )
    result = asyncio.run(
        agent.ainvoke(
            {"messages": [{"id": "user-2", "role": "user", "content": "画图"}]},
            context=ctx,
        )
    )
    assert result["messages"][-1].content == "已改为普通 Markdown 交付。"
    tool_msgs = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert len(tool_msgs) == 2
    assert "GENUI_REDACTED_INPUT" in str(tool_msgs[0].content)
    assert secret not in str(tool_msgs[0].content)
    assert "GENUI_ATTEMPT_LIMIT_EXCEEDED" in str(tool_msgs[1].content)


def test_mixed_valid_and_invalid_tool_calls_still_executes_valid_tool():
    executed: list[str] = []

    @tool
    def ping(label: str) -> str:
        """Ping tool."""
        executed.append(label)
        return f"pong:{label}"

    model = CapturingModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[{"name": "ping", "id": "ok-1", "args": {"label": "a"}}],
                invalid_tool_calls=[
                    {"name": "ping", "id": "bad-1", "args": '{"label":', "error": "parse"}
                ],
            ),
            AIMessage(content="ok finished"),
        ]
    )
    agent = create_agent(
        model,
        tools=[ping],
        middleware=[InvalidToolCallRecoveryMiddleware()],
    )
    result = asyncio.run(
        agent.ainvoke({"messages": [{"role": "user", "content": "run ping"}]})
    )
    assert executed == ["a"]
    assert result["messages"][-1].content == "ok finished"
    error_msgs = [m for m in result["messages"] if isinstance(m, ToolMessage) and m.tool_call_id == "bad-1"]
    assert len(error_msgs) == 1
    assert error_msgs[0].status == "error"


def test_repeated_invalid_tool_calls_stop_at_recovery_cap():
    @tool
    def ping(label: str) -> str:
        """Ping tool."""
        return label

    model = CapturingModel(
        responses=[
            AIMessage(
                content="",
                invalid_tool_calls=[{"name": "ping", "id": f"bad-{i}", "args": "{", "error": "parse"}],
            )
            for i in range(5)
        ]
    )
    agent = create_agent(
        model,
        tools=[ping],
        middleware=[InvalidToolCallRecoveryMiddleware(max_recoveries_per_turn=2)],
    )
    result = asyncio.run(
        agent.ainvoke({"messages": [{"role": "user", "content": "run"}]})
    )
    # 首次 + 2 次回跳重试 = 最多 3 次模型调用后停止
    assert model.calls == 3
    tool_msgs = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert len(tool_msgs) == 3
    assert "已达格式重试上限" in str(tool_msgs[1].content)
