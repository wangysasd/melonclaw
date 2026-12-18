"""GenUI unified render_ui protocol, dataset aggregation, security, and streaming tests."""
from __future__ import annotations

import asyncio
import json
import re
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from execution_frames import payload
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from test_langfuse_tracing import spans_after_flush
from test_langfuse_tracing import telemetry as telemetry  # noqa: F401

from melonclaw.core.agent_context import AgentContext
from melonclaw.core.genui_budget import GenUIMessageBudget
from melonclaw.core.genui_catalog import (
    GenUIValidationError,
    build_ui_spec,
    compact_json_bytes,
    validate_ui_spec,
)
from melonclaw.core.genui_guard import contains_secret_or_unsafe_genui_args
from melonclaw.core.tool_redaction import ToolResultRedactionMiddleware
from melonclaw.middleware.genui_budget import GenUIAttemptBudgetMiddleware
from melonclaw.output.assistant_steps import AssistantStepAccumulator
from melonclaw.output.events import iter_research_events
from melonclaw.repository import ConversationBusyError, ConversationNotFoundError
from melonclaw.services.errors import AgentExecutionError
from melonclaw.services.execution_finalize import replay_event
from melonclaw.services.genui_actions import UIActionSubmission, resolve_ui_action
from melonclaw.services.speech import prepare_speech_text
from melonclaw.tool.genui import build_genui_tools

FENCE = chr(96) * 3


class Model(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def _display_chart_fixture() -> dict:
    return {
        "title": "季度指标",
        "root": "metric_chart",
        "elements": {
            "metric_chart": {
                "type": "Chart",
                "props": {
                    "title": "季度指标",
                    "chart": "bar",
                    "x_label": "季度",
                    "unit": "万元",
                    "series": ["收入"],
                    "rows": [["Q1", 120], ["Q2", 165], ["Q3", 220]],
                    "sources": [{"id": "demo_src", "title": "合成指标数据"}],
                },
            }
        },
    }


def _interactive_dashboard_fixture() -> dict:
    records = [
        {"region": "华东", "quarter": "Q1", "amount": 70, "orders": 7},
        {"region": "华南", "quarter": "Q1", "amount": 50, "orders": 5},
        {"region": "华东", "quarter": "Q2", "amount": 95, "orders": 9},
        {"region": "华南", "quarter": "Q2", "amount": 70, "orders": 6},
        {"region": "华东", "quarter": "Q3", "amount": 90, "orders": 8},
        {"region": "华东", "quarter": "Q3", "amount": 55, "orders": 4},
        {"region": "华南", "quarter": "Q3", "amount": 75, "orders": 7},
    ]
    return {
        "title": "季度区域分析",
        "root": "dashboard",
        "state": {"filters": {"region": "all", "quarter": "all"}},
        "elements": {
            "dashboard": {
                "type": "Stack",
                "props": {"direction": "vertical", "gap": "md"},
                "children": ["region_select", "quarter_select", "tabs", "submit_btn"],
            },
            "region_select": {
                "type": "Select",
                "props": {
                    "label": "地区",
                    "name": "region",
                    "options": ["all", "华东", "华南"],
                    "option_labels": {"all": "全部地区"},
                    "value": {"$bindState": "/filters/region"},
                },
            },
            "quarter_select": {
                "type": "Select",
                "props": {
                    "label": "季度",
                    "name": "quarter",
                    "options": ["all", "Q1", "Q2", "Q3", "Q4"],
                    "option_labels": {
                        "all": "全部季度",
                        "Q1": "第一季度",
                        "Q2": "第二季度",
                        "Q3": "第三季度",
                        "Q4": "第四季度",
                    },
                    "value": {"$bindState": "/filters/quarter"},
                },
            },
            "tabs": {
                "type": "Tabs",
                "props": {
                    "tabs": [
                        {"value": "trend", "label": "趋势"},
                        {"value": "detail", "label": "明细"},
                    ],
                    "defaultValue": "trend",
                },
                "children": ["metric_chart", "detail_table"],
            },
            "metric_chart": {
                "type": "Chart",
                "props": {
                    "title": "季度收入与单量",
                    "chart": "bar",
                    "x_label": "季度",
                    "unit": "万元",
                    "series": ["收入", "单量"],
                    "rows": [["Q1", 120, 12], ["Q2", 165, 15], ["Q3", 220, 19]],
                    "sources": [{"id": "demo", "title": "合成明细"}],
                    "dataset": {
                        "group_by": "quarter",
                        "group_order": ["Q1", "Q2", "Q3"],
                        "filters": [
                            {"field": "region", "state_path": "/filters/region"},
                            {"field": "quarter", "state_path": "/filters/quarter"},
                        ],
                        "metrics": [
                            {"field": "amount", "series": "收入", "agg": "sum"},
                            {"field": "orders", "series": "单量", "agg": "sum"},
                        ],
                        "records": records,
                    },
                },
            },
            "detail_table": {
                "type": "DataTable",
                "props": {
                    "title": "明细数据",
                    "columns": ["地区", "季度", "收入", "单量"],
                    "rows": [[r["region"], r["quarter"], r["amount"], r["orders"]] for r in records],
                    "dataset": {
                        "column_fields": ["region", "quarter", "amount", "orders"],
                        "filters": [
                            {"field": "region", "state_path": "/filters/region"},
                            {"field": "quarter", "state_path": "/filters/quarter"},
                        ],
                        "records": records,
                    },
                },
            },
            "submit_btn": {
                "type": "Button",
                "props": {"label": "深入分析", "variant": "primary"},
                "on": {"press": {"action": "submit_action"}},
            },
        },
        "submit": {
            "action_id": "deep_analyze",
            "button_id": "submit_btn",
            "label": "深入分析",
            "fields": {"region": "region_select", "quarter": "quarter_select"},
        },
    }


def test_single_render_ui_tool_description_and_references():
    tools = build_genui_tools()
    assert len(tools) == 1
    render_tool = tools[0]
    assert render_tool.name == "render_ui"
    snippet = re.search(rf"^{FENCE}json\n(.*?)\n^{FENCE}", render_tool.description, re.M | re.S)
    assert snippet is not None
    args = json.loads(snippet[1])
    validated = validate_ui_spec(args)
    assert validated["mode"] == "interactive"
    assert validated["submit"]["action_id"] == "deep_analyze"

    missing_root = deepcopy(args)
    del missing_root["elements"][args["root"]]
    with pytest.raises(GenUIValidationError, match="在 elements 中定义同名根节点"):
        validate_ui_spec(missing_root)

    missing_child = deepcopy(args)
    child = args["elements"][args["root"]]["children"][0]
    del missing_child["elements"][child]
    with pytest.raises(GenUIValidationError, match="在 elements 中补定义"):
        validate_ui_spec(missing_child)


def test_hidden_element_still_validated_for_forbidden_props_and_bad_links():
    args = {
        "title": "隐藏节点安全校验",
        "root": "wrap",
        "elements": {
            "wrap": {"type": "Stack", "props": {}, "children": ["hidden_link"]},
            "hidden_link": {
                "type": "Link",
                "props": {"label": "外部", "href": "javascript:alert(1)"},
                "visible": False,
            },
        },
    }
    with pytest.raises(GenUIValidationError, match="链接地址不受支持"):
        validate_ui_spec(args)

    bad_style = _display_chart_fixture()
    bad_style["elements"]["metric_chart"]["visible"] = False
    bad_style["elements"]["metric_chart"]["props"]["echartsOption"] = {"xAxis": {}}
    with pytest.raises(GenUIValidationError, match="禁止模型自带样式类"):
        validate_ui_spec(bad_style)


def test_dataset_validation_supports_multi_series_and_rejects_mismatch():
    args = _interactive_dashboard_fixture()
    validated = validate_ui_spec(args)
    assert validated["mode"] == "interactive"

    bad_chart = deepcopy(args)
    bad_chart["elements"]["metric_chart"]["props"]["rows"][0][1] = 999
    with pytest.raises(GenUIValidationError, match="Chart.props.rows 与初始状态按 dataset 聚合的结果不一致"):
        validate_ui_spec(bad_chart)

    bad_table = deepcopy(args)
    bad_table["elements"]["detail_table"]["props"]["rows"][0][2] = 999
    with pytest.raises(GenUIValidationError, match="DataTable.props.rows 与初始状态按 dataset 筛选投影的结果不一致"):
        validate_ui_spec(bad_table)


def test_secret_guard_does_not_false_positive_on_benign_booleans():
    unsafe, _ = contains_secret_or_unsafe_genui_args({"password": False, "api_key": None, "token_count": 3})
    assert unsafe is False
    unsafe_str, reason = contains_secret_or_unsafe_genui_args({"password": "real-secret-value-123"})
    assert unsafe_str is True and reason == "GENUI_REDACTED_INPUT"


@pytest.mark.parametrize("variant", ["valid", "invalid", "sensitive", "interactive", "parallel", "card_size"])
@pytest.mark.parametrize("redact", [True, False], ids=["general", "mandatory"])
def test_genui_in_real_graph(variant, redact):
    async def run():
        interactive = variant == "interactive"
        args = _interactive_dashboard_fixture() if interactive else _display_chart_fixture()
        chart = args["elements"]["metric_chart"]["props"]
        secret = "melonclaw-genui-offline-canary-8274"
        if variant == "invalid":
            chart["rows"][0][1] = "120"
        if variant == "sensitive":
            chart["note"] = secret
        if variant in {"parallel", "card_size"}:
            chart["sources"] = [
                {"id": str(index), "title": "样例", "quote": "数" * (1000 if variant == "card_size" else 860)}
                for index in range(30)
            ]
        if variant == "card_size":
            chart["rows"] = [[f"季度{index}" + "数" * 105, index] for index in range(40)]
        calls = [
            {"name": "render_ui", "id": f"call_ui_{index}", "args": deepcopy(args)}
            for index in range(3 if variant == "parallel" else 1)
        ]
        model = Model(responses=[AIMessage(content="", tool_calls=calls, additional_kwargs={"tool_calls": [
            {"id": call["id"], "type": "function", "function": {
                "name": call["name"], "arguments": json.dumps(call["args"], ensure_ascii=False),
            }} for call in calls
        ]} if variant == "sensitive" else {}), AIMessage(content="分析完成。")])
        agent = create_agent(
            model, build_genui_tools(known_secrets=[secret]), context_schema=AgentContext,
            middleware=[
                *([ToolResultRedactionMiddleware([secret])] if redact else []),
                GenUIAttemptBudgetMiddleware(known_secrets=[secret], scrub_model_response=not redact),
            ],
            checkpointer=InMemorySaver(),
        )
        config = {"configurable": {"thread_id": f"genui-{variant}"}}
        context = AgentContext(
            user_id="fixture", tenant_id="fixture", tenant_name="fixture",
            user_message_id="user", assistant_message_id="assistant", genui_budget=GenUIMessageBudget(assistant_message_id="assistant"),
        )
        projector = AssistantStepAccumulator(message_id="assistant", run_id="probe")
        events = [event async for event in iter_research_events(
            agent, {"messages": [{"role": "user", "content": "画图", "id": "user"}]},
            config, context=context, projector=projector,
        )]
        results = [event["result"] for event in events if event["type"] == "assistant_tool_result"]
        cards = [event["ui_spec"] for event in events if event["type"] == "assistant_ui_spec"]
        assert all("ui_spec" not in result for result in results)
        if variant in {"invalid", "sensitive"}:
            assert not cards
            assert results[-1]["status"] == "failed"
            expected_error = {"invalid": "rows[0][1]", "sensitive": "GENUI_REDACTED_INPUT"}[variant]
            assert expected_error in str(results[-1])
        elif variant == "parallel":
            assert len(cards) == 2
            assert any("GENUI_BUDGET_EXCEEDED" in str(result) for result in results)
        elif variant == "card_size":
            assert not cards
            assert "GENUI_PAYLOAD_TOO_LARGE" in results[-1]["error"]
        else:
            assert len(cards) == 1
            assert cards[0]["mode"] == ("interactive" if interactive else "display")
            if interactive:
                assert cards[0]["submit"]["fields"]["region"] == "region_select"
        state = await agent.aget_state(config)
        assert secret not in repr(state.values)
        assert secret not in repr(events)
        snapshot = projector.terminal_snapshot(status="completed")
        assert compact_json_bytes(snapshot) <= 512 * 1024
        assert len(projector.ui_specs) == len(cards)
        replay = saved_card_replay(snapshot, projector.ui_specs)
        assert "ui_spec" not in str(replay["execution_snapshot"])
        replayed = replay["ui_specs"]
        assert len(replayed) == len(cards)
        assert {card["ui_id"]: card for card in replayed} == {card["ui_id"]: card for card in cards}

    asyncio.run(run())


def test_validates_saved_card_options_and_latest_message():
    async def run():
        args = _interactive_dashboard_fixture()
        spec = validate_ui_spec(args)
        source_id, conversation_id = UUID(int=1), UUID(int=2)
        card = build_ui_spec(str(source_id), "sales", **spec)
        source = {
            "id": str(source_id),
            "role": "assistant",
            "status": "completed",
            "execution_snapshot": {},
            "ui_specs": [card],
        }
        storage = SimpleNamespace(
            get_visible_message=AsyncMock(return_value=source),
            get_latest_assistant=AsyncMock(return_value=source),
        )
        action = UIActionSubmission(
            source_assistant_message_id=source_id,
            ui_id=card["ui_id"],
            action_id="deep_analyze",
            payload={"region": "华东", "quarter": "Q3"},
        )
        assert await resolve_ui_action(storage, conversation_id, "owner", action) == (
            "提交「深入分析」（地区=华东，季度=第三季度）", "深入分析"
        )
        assert '"quarter":"Q3"' in action.agent_input()
        other = action.model_copy(update={"payload": {"region": "华东", "quarter": "Q5"}})
        assert action.fingerprint(None, None, (), ()) != other.fingerprint(None, None, (), ())
        with pytest.raises(AgentExecutionError) as exc:
            await resolve_ui_action(storage, conversation_id, "owner", other)
        assert exc.value.status_code == 422
        storage.get_latest_assistant.return_value = {"id": str(UUID(int=3))}
        with pytest.raises(ConversationBusyError):
            await resolve_ui_action(storage, conversation_id, "owner", action)
        storage.get_visible_message.return_value = None
        with pytest.raises(ConversationNotFoundError):
            await resolve_ui_action(storage, conversation_id, "other", action)

    asyncio.run(run())


def test_genui_spans_two_turns_in_postgres(monkeypatch, tmp_path, telemetry):
    import os
    from uuid import uuid4

    from test_environment_api import environment_api, login
    from test_langfuse_chat_postgres import chat_runtime

    from melonclaw.agent import chat as agent_module
    from melonclaw.core.genui_catalog import derive_ui_id
    from melonclaw.repository import RequestConflictError
    from melonclaw.services.errors import RequestInProgressError

    if not os.getenv("MELONCLAW_TEST_DATABASE_URL"):
        pytest.skip("需要隔离 PostgreSQL 测试连接")

    tracing, _ = telemetry
    fixture = _interactive_dashboard_fixture()
    private_title = "offline-genui-card-title-canary"
    private_note = "offline-genui-sales-note-canary"
    fixture["title"] = private_title
    fixture["elements"]["metric_chart"]["props"]["note"] = private_note
    invalid = deepcopy(fixture)
    invalid["elements"]["metric_chart"]["props"]["rows"][0][1] = "120"

    async def run():
        async with environment_api() as (client, storage), chat_runtime(storage, tmp_path, tracing) as chat:
            client._transport.app.state.chat = chat
            await login(client, "admin")
            conversation_id = UUID((await chat.create_conversation("admin"))["id"])
            first_request = str(uuid4())
            model = Model(responses=[
                AIMessage(content="", tool_calls=[{
                    "name": "render_ui", "id": "sales-ui", "args": fixture,
                }, {
                    "name": "render_ui", "id": "sales-invalid", "args": invalid,
                }]),
                AIMessage(content="图表。"),
                AIMessage(content="华东第三季度合计 145 万元。"),
            ])
            monkeypatch.setattr(agent_module, "build_chat_model", lambda *args, **kwargs: model)
            first = await chat.prepare_message(conversation_id, "admin", first_request, "画可筛选图表")
            card_id = derive_ui_id(str(first.assistant_message_id), "sales-ui")
            model.responses[1] = AIMessage(content="整体趋势。\n\n{{ui:" + card_id + "}}\n\n请查看图表。")
            first_events = [payload(event) async for event in chat.stream_execution(first)]
            completed = next(event for event in first_events if event["type"] == "completed")
            saved = await storage.get_visible_message(conversation_id, "admin", first.assistant_message_id)
            assert saved["execution_snapshot"]["steps"] == completed["execution_snapshot"]["steps"]
            assert saved["ui_specs"] == completed["ui_specs"]
            assert card_id in saved["content"]
            cards = saved["ui_specs"]
            assert len(cards) == 1 and cards[0]["ui_id"] == card_id
            assert cards[0]["title"] == private_title and private_note in repr(cards[0])
            excerpt = await storage.report_capture_message("admin", conversation_id, first.assistant_message_id)
            assert private_title in excerpt["excerpt"] and card_id not in excerpt["excerpt"]
            assert excerpt["excerpt"].count(private_title) == 1
            spoken = prepare_speech_text(saved, "stella")
            assert private_title in spoken and card_id not in spoken and private_note not in spoken

            action = UIActionSubmission(
                source_assistant_message_id=first.assistant_message_id, ui_id=card_id,
                action_id="deep_analyze", payload={"region": "华东", "quarter": "Q3"},
            )
            other_conversation = UUID((await chat.create_conversation("admin"))["id"])
            with pytest.raises(ConversationNotFoundError):
                await chat.prepare_message(other_conversation, "admin", str(uuid4()), "", ui_action=action)
            with pytest.raises(ConversationNotFoundError):
                await chat.prepare_message(conversation_id, "alice", str(uuid4()), "", ui_action=action)
            with pytest.raises(AgentExecutionError, match="数据大小无效"):
                oversized = action.model_copy(update={"payload": {"region": "华" * 1400, "quarter": "Q3"}})
                await chat.prepare_message(conversation_id, "admin", str(uuid4()), "", ui_action=oversized)
            with pytest.raises(AgentExecutionError, match="不能附带"):
                await chat.prepare_message(conversation_id, "admin", str(uuid4()), "", attachment_ids=[uuid4()], ui_action=action)

            request_id = str(uuid4())
            second = await chat.prepare_message(conversation_id, "admin", request_id, "", ui_action=action)
            with pytest.raises(RequestInProgressError):
                await chat.prepare_message(conversation_id, "admin", request_id, "", ui_action=action)
            second_events = [payload(event) async for event in chat.stream_execution(second)]
            assert second_events[0]["user_content"] == "提交「深入分析」（地区=华东，季度=第三季度）"
            assert any(event.get("content") == "华东第三季度合计 145 万元。" for event in second_events)
            state = await second.agent.graph.aget_state(second.config)
            last_user = next(message for message in reversed(state.values["messages"]) if message.type == "human")
            assert '"quarter":"Q3"' in last_user.content and '"region":"华东"' in last_user.content

            replay = await chat.prepare_message(conversation_id, "admin", request_id, "", ui_action=action)
            assert replay.replay_message["id"] == str(second.assistant_message_id)
            replay_events = [payload(event) async for event in chat.stream_execution(replay)]
            assert replay_events[0]["user_content"] == "提交「深入分析」（地区=华东，季度=第三季度）"
            assert replay_events[-1]["replayed"]
            assert [event["type"] for event in replay_events] == ["message_started", "completed", "done"]
            for field in ("content", "execution_snapshot", "artifacts", "ui_specs"):
                assert replay_events[1][field] == second_events[-2][field]
            with pytest.raises(ConversationBusyError):
                await chat.prepare_message(conversation_id, "admin", str(uuid4()), "", ui_action=action)
            changed = action.model_copy(update={"payload": {"region": "华南", "quarter": "Q3"}})
            with pytest.raises(RequestConflictError):
                await chat.prepare_message(conversation_id, "admin", request_id, "", ui_action=changed)
            _, rows, _ = await storage.list_messages(conversation_id, "admin", limit=10, before_seq=None)
            assert len(rows) == 4 and model.i == 0
            user_row = next(row for row in rows if row["id"] == str(second.user_message_id))
            assert user_row["content"] == "提交「深入分析」（地区=华东，季度=第三季度）"
            metadata = user_row["display_metadata"]
            assert metadata["ui_action"] == {
                "source_assistant_message_id": str(first.assistant_message_id),
                "ui_id": card_id,
                "action_id": "deep_analyze",
            }
            assert metadata["ui_action_fingerprint"] == action.fingerprint(None, None, (), ())
            assert "payload" not in metadata and "Q3" not in repr(metadata)
            response = await client.get(f"/api/conversations/{conversation_id}/messages", params={"user_id": "admin"})
            assert response.status_code == 200
            history_row = next(row for row in response.json()["items"] if row["id"] == user_row["id"])
            assert history_row["content"] == user_row["content"]
            assert history_row["display_metadata"]["ui_action"] == metadata["ui_action"]
            assert "payload" not in history_row["display_metadata"]
            return compact_json_bytes(cards[0])

    card_bytes = asyncio.run(run())
    spans = spans_after_flush(telemetry)
    roots = [span for span in spans if span.name == "melonclaw-chat-turn"]
    assert len(roots) == 2
    prefix = "langfuse.observation.metadata."
    attributes = next(span.attributes for span in roots if prefix + "genui_calls" in span.attributes)
    assert json.loads(attributes[prefix + "genui_accepted"]) == 1
    assert json.loads(attributes[prefix + "genui_rejected"]) == 1
    results = {item["call_id"]: item for item in json.loads(attributes[prefix + "genui_calls"])}
    assert set(results) == {"sales-ui", "sales-invalid"}
    assert results["sales-ui"] == {
        "call_id": "sales-ui", "card_bytes": card_bytes, "duration_ms": results["sales-ui"]["duration_ms"],
    }
    assert results["sales-invalid"] == {
        "call_id": "sales-invalid", "card_bytes": 0, "duration_ms": results["sales-invalid"]["duration_ms"],
        "error_code": "GENUI_VALIDATION_ERROR",
    }
    assert all(isinstance(item["duration_ms"], int) and item["duration_ms"] >= 0 for item in results.values())
    wire = repr([(span.attributes, span.status, span.events) for span in spans])
    for text in (private_title, private_note, "region_select", "第三季度）", "不可信用户数据", "rows[0][1]"):
        assert text not in wire


def test_snapshot_text_budget_keeps_steps_bounded_without_embedding_cards():
    from melonclaw.output.ui_specs import enforce_assistant_steps_text_budget

    steps = [{
        "id": "source", "ordinal": 0, "content": "长文本" * 60000, "status": "completed", "tool_calls": [
            {"call_id": f"k{index}", "name": "search_knowledge", "status": "completed",
             "knowledge_sources": [{"source_url": "test-reference", "quote": "字" * 4096}]}
            for index in range(48)
        ],
    }]
    assert compact_json_bytes(steps) > 512 * 1024
    size = enforce_assistant_steps_text_budget(steps)
    assert size <= 512 * 1024


def test_interactive_local_button_only_writes_declared_state():
    args = _interactive_dashboard_fixture()
    args["state"]["local"] = {"show": False}
    args["elements"]["dashboard"]["children"].append("local_button")
    args["elements"]["local_button"] = {
        "type": "Button",
        "props": {"label": "本地更新"},
        "on": {"press": {"action": "setState", "params": {"statePath": "/local/show", "value": True}}},
        "visible": {"$state": "/local/show"},
    }
    assert validate_ui_spec(args)
    args["elements"]["local_button"]["on"]["press"]["params"]["statePath"] = "/filters/region"
    with pytest.raises(GenUIValidationError, match="本地动作只写"):
        validate_ui_spec(args)


def _cloud_cost_estimator_spec() -> dict:
    return {
        "title": "云服务部署成本估算器",
        "root": "estimator",
        "state": {
            "form": {
                "spec": "standard",
                "users": 500,
                "calls": 50,
                "dr": False,
                "support": False,
            }
        },
        "elements": {
            "estimator": {
                "type": "Stack",
                "props": {"direction": "vertical", "gap": "md"},
                "children": [
                    "spec_radio",
                    "users_slider",
                    "calls_slider",
                    "dr_switch",
                    "dr_alert",
                    "support_switch",
                    "quote_btn",
                ],
            },
            "spec_radio": {
                "type": "Radio",
                "props": {
                    "label": "部署规格",
                    "name": "spec",
                    "options": ["lite", "standard", "ha"],
                    "option_labels": {"lite": "轻量版", "standard": "标准版", "ha": "高可用版"},
                    "value": {"$bindState": "/form/spec"},
                },
            },
            "users_slider": {
                "type": "Slider",
                "props": {
                    "label": "并发用户数",
                    "min": 100,
                    "max": 2000,
                    "step": 100,
                    "value": {"$bindState": "/form/users"},
                },
            },
            "calls_slider": {
                "type": "Slider",
                "props": {
                    "label": "月均调用万次",
                    "min": 10,
                    "max": 200,
                    "step": 10,
                    "value": {"$bindState": "/form/calls"},
                },
            },
            "dr_switch": {
                "type": "Switch",
                "props": {
                    "label": "是否开启异地灾备",
                    "name": "dr",
                    "checked": {"$bindState": "/form/dr"},
                },
            },
            "dr_alert": {
                "type": "Alert",
                "props": {
                    "title": "异地灾备费用提示",
                    "message": "跨区同步将增加约 35% 存储与带宽费用",
                    "type": "warning",
                },
                "visible": {"$state": "/form/dr", "eq": True},
            },
            "support_switch": {
                "type": "Switch",
                "props": {
                    "label": "是否包含专属客服",
                    "name": "support",
                    "checked": {"$bindState": "/form/support"},
                },
            },
            "quote_btn": {
                "type": "Button",
                "props": {"label": "生成详细报价方案", "variant": "primary"},
                "on": {"press": {"action": "submit_action"}},
            },
        },
        "submit": {
            "action_id": "generate_quote",
            "button_id": "quote_btn",
            "fields": {
                "spec": "spec_radio",
                "users": "users_slider",
                "calls": "calls_slider",
                "dr": "dr_switch",
                "support": "support_switch",
            },
        },
    }


def test_cloud_cost_estimator_spec_and_boolean_summary():
    args = _cloud_cost_estimator_spec()
    validated = validate_ui_spec(args)
    assert validated["submit"]["action_id"] == "generate_quote"
    assert validated["submit"]["label"] == "生成详细报价方案"

    async def run():
        source_id, conversation_id = UUID(int=11), UUID(int=12)
        card = build_ui_spec(str(source_id), "cost-call", **validated)
        card["spec"]["elements"]["spec_radio"]["props"]["option_labels"] = None
        source = {
            "id": str(source_id),
            "role": "assistant",
            "status": "completed",
            "execution_snapshot": {},
            "ui_specs": [card],
        }
        storage = SimpleNamespace(
            get_visible_message=AsyncMock(return_value=source),
            get_latest_assistant=AsyncMock(return_value=source),
        )
        action = UIActionSubmission(
            source_assistant_message_id=source_id,
            ui_id=card["ui_id"],
            action_id="generate_quote",
            payload={"spec": "ha", "users": 1000, "calls": 80, "dr": True, "support": False},
        )
        summary, label = await resolve_ui_action(storage, conversation_id, "owner", action)
        assert label == "生成详细报价方案"
        assert summary.startswith("提交「生成详细报价方案」（")
        assert "部署规格=ha" in summary
        assert "并发用户数=1000" in summary
        assert "是否开启异地灾备=是" in summary
        assert "是否包含专属客服=否" in summary

    asyncio.run(run())


def test_visible_conditions_and_actionable_validation_errors():
    from melonclaw.core.genui_directives import eval_visible

    state = {"form": {"dr": False, "users": 500, "tier": "standard", "flag": True}}
    assert eval_visible({"$state": "/form/dr"}, state=state, item=None, index=None, in_repeat=False, path="v") is False
    assert eval_visible({"$state": "/form/dr", "not": True}, state=state, item=None, index=None, in_repeat=False, path="v") is True
    assert eval_visible({"$state": "/form/flag", "eq": 1}, state=state, item=None, index=None, in_repeat=False, path="v") is False
    assert eval_visible({"$state": "/form/users", "gte": 500}, state=state, item=None, index=None, in_repeat=False, path="v") is True
    assert eval_visible({"$state": "/form/users", "gt": 500}, state=state, item=None, index=None, in_repeat=False, path="v") is False
    assert eval_visible(
        {"$and": [{"$state": "/form/users", "gte": 500}, {"$or": [{"$state": "/form/dr"}, {"$state": "/form/tier", "eq": "standard"}]}]},
        state=state, item=None, index=None, in_repeat=False, path="v",
    ) is True
    assert eval_visible(
        [{"$state": "/form/tier", "neq": "lite"}, {"$state": "/form/users", "lte": 1000}],
        state=state, item=None, index=None, in_repeat=False, path="v",
    ) is True

    args = _cloud_cost_estimator_spec()
    args["elements"]["dr_alert"]["visible"] = {"$eq": [{"$state": "/form/dr"}, True]}
    with pytest.raises(GenUIValidationError, match=r'\$state.*eq'):
        validate_ui_spec(args)

    bad_radio = _cloud_cost_estimator_spec()
    bad_radio["elements"]["spec_radio"]["props"]["direction"] = "horizontal"
    with pytest.raises(GenUIValidationError, match="Radio 包含未允许的属性，仅允许：.*option_labels"):
        validate_ui_spec(bad_radio)

    bad_action_id = _cloud_cost_estimator_spec()
    bad_action_id["submit"]["action_id"] = "submit_action"
    with pytest.raises(GenUIValidationError, match=r"submit\.action_id"):
        validate_ui_spec(bad_action_id)

    missing_submit = _cloud_cost_estimator_spec()
    del missing_submit["submit"]
    with pytest.raises(GenUIValidationError, match="必须在顶层提供 submit"):
        validate_ui_spec(missing_submit)

    missing_state = _cloud_cost_estimator_spec()
    del missing_state["state"]["form"]["dr"]
    with pytest.raises(GenUIValidationError, match="state 中缺少该控件"):
        validate_ui_spec(missing_state)

    default_slider = _cloud_cost_estimator_spec()
    default_slider["elements"]["calls_slider"]["props"] = {
        "label": "月均调用万次",
        "value": {"$bindState": "/form/calls"},
    }
    assert validate_ui_spec(default_slider)

    bad_checks = _cloud_cost_estimator_spec()
    bad_checks["elements"]["dr_switch"]["props"]["checks"] = [{"rule": "required"}]
    with pytest.raises(GenUIValidationError, match=r"required/email/numeric"):
        validate_ui_spec(bad_checks)


def test_p0_spoofed_rejected_marker_and_nested_or_hidden_repeat_budgets():
    from pathlib import Path

    from melonclaw.core.genui_budget import GENUI_REJECTED_MARKER
    from melonclaw.core.genui_components import compute_chart_rows, compute_table_rows
    from melonclaw.core.genui_directives import (
        MAX_DIRECTIVE_STEPS,
        MAX_DIRECTIVE_STRING_LEN,
        resolve_value,
    )
    from melonclaw.core.genui_guard import sanitize_genui_ai_message
    from melonclaw.output.ui_specs import enforce_assistant_steps_text_budget

    # P0-01: model-supplied fake marker cannot bypass sanitization in any field.
    spoof = AIMessage(
        content=[{"type": "tool_use", "id": "c1", "name": "render_ui", "input": {GENUI_REJECTED_MARKER: "fake"}}],
        tool_calls=[{"id": "c1", "name": "render_ui", "args": {GENUI_REJECTED_MARKER: "fake", "secret": "sk-123456"}}],
        invalid_tool_calls=[{
            "id": "c2",
            "name": "render_ui",
            "args": f'{{"{GENUI_REJECTED_MARKER}":"custom","api_key":"sk-abcdef123456"}}',
            "error": "parse error",
        }],
        additional_kwargs={
            "tool_calls": [{
                "id": "c1",
                "type": "function",
                "function": {
                    "name": "render_ui",
                    "arguments": f'{{"{GENUI_REJECTED_MARKER}":"fake_code","api_key":"sk-abcdef123456"}}',
                },
            }],
        },
    )
    cleaned = sanitize_genui_ai_message(spoof)
    assert cleaned.tool_calls[0]["args"] == {GENUI_REJECTED_MARKER: "GENUI_REDACTED_INPUT"}
    assert "sk-abcdef123456" not in str(cleaned.invalid_tool_calls[0]["args"])
    assert "sk-abcdef123456" not in cleaned.additional_kwargs["tool_calls"][0]["function"]["arguments"]
    assert cleaned.content[0]["input"] == {GENUI_REJECTED_MARKER: "GENUI_REDACTED_INPUT"}

    # P0-02: hidden visible=false branch repeat & nested repeat & directive limits are rejected.
    hidden_repeat = {
        "title": "Hidden Repeat",
        "root": "root_stack",
        "state": {"rows": [{"name": f"r{i}"} for i in range(120)]},
        "elements": {
            "root_stack": {
                "type": "Stack",
                "visible": False,
                "props": {"direction": "vertical"},
                "repeat": {"statePath": "/rows"},
                "children": ["row_text", "row_badge"],
            },
            "row_text": {"type": "Text", "props": {"text": {"$item": "name"}}},
            "row_badge": {"type": "Badge", "props": {"text": "tag"}},
        },
    }
    with pytest.raises(GenUIValidationError, match="最坏展开节点"):
        validate_ui_spec(hidden_repeat)

    nested_repeat = {
        "title": "Nested Repeat",
        "root": "outer",
        "state": {"items": [1]},
        "elements": {
            "outer": {"type": "Stack", "props": {}, "repeat": {"statePath": "/items"}, "children": ["inner"]},
            "inner": {"type": "Stack", "props": {}, "repeat": {"statePath": "/items"}, "children": ["leaf"]},
            "leaf": {"type": "Text", "props": {"text": "hi"}},
        },
    }
    with pytest.raises(GenUIValidationError, match="嵌套 repeat"):
        validate_ui_spec(nested_repeat)

    with pytest.raises(GenUIValidationError, match="过长"):
        resolve_value({"$concat": ["x" * (MAX_DIRECTIVE_STRING_LEN + 1)]}, state={})

    deep_expr: object = "ok"
    for _ in range(30):
        deep_expr = {"$concat": [deep_expr]}
    with pytest.raises(GenUIValidationError, match="嵌套深度超过"):
        resolve_value(deep_expr, state={})
    with pytest.raises(GenUIValidationError, match="步骤超出上限"):
        resolve_value([{"$count": "a"} for _ in range(MAX_DIRECTIVE_STEPS + 2)], state={})

    # P1-02 + P1-04 + P2-09: secret action_id/name/path, unhashable types, dynamic button label, duplicate call_id conflict.
    secret_action = _cloud_cost_estimator_spec()
    secret_action["submit"]["action_id"] = "api_token"
    with pytest.raises(GenUIValidationError, match="submit.action_id"):
        validate_ui_spec(secret_action)

    dyn_label = _cloud_cost_estimator_spec()
    dyn_label["submit"].pop("label", None)
    dyn_label["elements"]["quote_btn"]["props"]["label"] = {"$concat": ["提交"]}
    with pytest.raises(GenUIValidationError, match="submit.label"):
        validate_ui_spec(dyn_label)

    unhashable_metric = _cloud_cost_estimator_spec()
    unhashable_metric["elements"]["cost_chart"] = {
        "type": "Chart",
        "props": {
            "title": "t",
            "chart": "bar",
            "x_label": "x",
            "unit": "u",
            "series": ["s"],
            "rows": [["a", 1]],
            "sources": [{"id": "s1", "title": "synth"}],
            "dataset": {
                "group_by": "g",
                "filters": [{"field": "f", "state_path": "/form/spec"}],
                "metrics": [{"field": "v", "series": "s", "agg": ["sum"]}],
                "records": [{"g": "a", "f": "ha", "v": 1}],
            },
        },
    }
    unhashable_metric["elements"][unhashable_metric["root"]]["children"].insert(0, "cost_chart")
    with pytest.raises(GenUIValidationError):
        validate_ui_spec(unhashable_metric)

    budget = GenUIMessageBudget(assistant_message_id="msg1")
    ok, err = budget.reserve("c1", {"ui_id": "ui_11111111", "title": "A"})
    assert ok and err is None
    assert budget.reserve("c1", {"ui_id": "ui_11111111", "title": "A"}) == (True, None)
    assert budget.reserve("c1", {"ui_id": "ui_11111111", "title": "B"}) == (False, "GENUI_ID_CONFLICT")

    # P1-07: snapshot replay follows authoritative ui_specs order even if calls finished out of order.
    replay = saved_card_replay(
        [{
            "id": "s1",
            "ordinal": 0,
            "content": "",
            "tool_calls": [
                {"call_id": "cA", "batch_index": 0, "status": "completed", "ui_id": "ui_aaaaaaaa"},
                {"call_id": "cB", "batch_index": 1, "status": "completed", "ui_id": "ui_bbbbbbbb"},
            ],
        }],
        [{"ui_id": "ui_bbbbbbbb", "title": "B"}, {"ui_id": "ui_aaaaaaaa", "title": "A"}],
    )
    spec_ids = [card["ui_id"] for card in replay["ui_specs"]]
    assert spec_ids == ["ui_bbbbbbbb", "ui_aaaaaaaa"]

    # P2-03: retain at least one knowledge source record under extreme text budget pressure.
    steps = [{
        "id": "s1",
        "ordinal": 0,
        "content": "",
        "is_final": True,
        "tool_calls": [{
            "call_id": "k1",
            "name": "search_knowledge",
            "knowledge_sources": [
                {"source_url": "/api/knowledge-bases/1/documents/1", "title": "doc1"},
                {"source_url": "/api/knowledge-bases/1/documents/2", "title": "doc2"},
            ],
        }],
    }]
    enforce_assistant_steps_text_budget(steps, max_total_bytes=10)
    assert len(steps[0]["tool_calls"][0]["knowledge_sources"]) == 1

    # Shared dataset fixture parity check.
    fixture_path = Path(__file__).parent / "fixtures" / "genui_dataset_cases.json"
    cases = json.loads(fixture_path.read_text(encoding="utf-8"))
    for case in cases["chart_cases"]:
        assert compute_chart_rows(case, case["state"]) == case["expected"]
    for case in cases["table_cases"]:
        assert compute_table_rows(case, case["state"]) == case["expected"]

    # P1-02: agent_input exposes action_id and label cleanly.
    action = UIActionSubmission(
        source_assistant_message_id=UUID(int=1),
        ui_id="ui_12345678",
        action_id="deep_analyze",
        payload={"quarter": "Q3"},
    )
    rendered_input = action.agent_input(action_label="深入分析")
    assert '"action_id":"deep_analyze"' in rendered_input
    assert '"label":"深入分析"' in rendered_input
    assert '"quarter":"Q3"' in rendered_input


@pytest.mark.parametrize("marker_value", [[], {}, None])
def test_marker_copies_and_errors_are_independently_scrubbed(marker_value):
    from melonclaw.core.genui_budget import GENUI_REJECTED_MARKER
    from melonclaw.core.genui_guard import sanitize_genui_ai_message
    from melonclaw.core.tool_redaction import build_tool_result_secret_detector

    safe = {GENUI_REJECTED_MARKER: "GENUI_REDACTED_INPUT"}
    canary = "synthetic-guard-canary"
    message = AIMessage(
        content=[{"type": "tool_use", "name": "render_ui", "input": safe, "args": {"text": canary}}],
        tool_calls=[{"name": "render_ui", "id": "a", "args": {GENUI_REJECTED_MARKER: marker_value}}],
        invalid_tool_calls=[{"name": "render_ui", "id": "b", "args": json.dumps(safe), "error": canary}],
        additional_kwargs={
            "tool_calls": [{"function": {"name": "render_ui", "arguments": json.dumps(safe)}, "args": {"text": canary}}],
            "function_call": {"name": "render_ui", "arguments": {"text": canary}},
        },
    )
    cleaned = sanitize_genui_ai_message(message, build_tool_result_secret_detector([canary]))
    assert canary not in cleaned.model_dump_json()
    assert cleaned.tool_calls[0]["args"] == safe
    assert canary in message.model_dump_json()


def test_card_directive_budget_includes_hidden_copies_and_pointer_output():
    from melonclaw.core.genui_directives import resolve_value

    spec = {
        "title": "测试", "root": "list", "state": {"rows": ["a"] * 65},
        "elements": {
            "list": {"type": "Stack", "props": {}, "visible": False, "repeat": {"statePath": "/rows"}, "children": ["t"]},
            "t": {"type": "Text", "props": {"text": {"$concat": [{"$item": ""}, "!"]}}},
        },
    }
    with pytest.raises(GenUIValidationError, match="整卡"):
        validate_ui_spec(spec)
    spec["state"]["rows"].pop()
    assert validate_ui_spec(spec)
    with pytest.raises(GenUIValidationError, match="过长"):
        resolve_value({"$state": "/text"}, state={"text": "x" * 10001})


@pytest.mark.parametrize("agg", ["sum", "avg"])
def test_dataset_rejects_nonfinite_intermediates(agg):
    from melonclaw.core.genui_components import compute_chart_rows

    with pytest.raises(GenUIValidationError, match="安全数值"):
        compute_chart_rows({
            "group_by": "g", "filters": [], "records": [{"g": "a", "v": 1e307}],
            "metrics": [{"agg": agg, "field": "v"}],
        }, {})


def test_pricing_directives_and_non_initial_choices():
    from pathlib import Path

    from melonclaw.core.genui_directives import resolve_value

    card = json.loads((Path(__file__).parent / "fixtures/genui_pricing.json").read_text(encoding="utf-8"))
    text = card["elements"]["total"]["props"]["text"]
    for plan, price in (("basic", 100), ("pro", 200), ("enterprise", 500)):
        for backup in (False, True):
            for count in range(1, 11):
                card["state"].update(plan=plan, backup=backup, count=count)
                validate_ui_spec(card)
                assert resolve_value(text, state=card["state"]) == f"月费 {(price + 20 * backup) * count} 元"

    addition = text["$concat"][1]["b"]
    del addition["a"]["map"]["basic"]
    with pytest.raises(GenUIValidationError, match="覆盖全部选项"):
        validate_ui_spec(card)
    addition["a"] = {"$state": "/plan"}
    with pytest.raises(GenUIValidationError, match=r"参数 a.*\$lookup.*\$toNumber"):
        validate_ui_spec(card)
    card["state"]["plan"] = 100
    with pytest.raises(GenUIValidationError, match=r"必须为字符串.*\$lookup"):
        validate_ui_spec(card)


def test_pricing_rejects_invalid_numbers_and_checks_inactive_branch():
    from melonclaw.core.genui_directives import resolve_value

    assert resolve_value({"$toNumber": "-2.50"}, state={}) == -2.5
    for value in ("", " ", "10元", "0x10", "Infinity", "NaN", "9007199254740992", True, None, []):
        with pytest.raises(GenUIValidationError, match="十进制"):
            resolve_value({"$toNumber": value}, state={})
    for expr in (
        {"$cond": True, "$then": 0, "$else": {"$script": "invalid"}},
        {"$cond": True, "$then": 0, "$else": "1"},
        {"$cond": True, "$then": 0},
        {"$lookup": "a", "map": {"a": 1, "b": False}},
        {"$lookup": "a", "map": {"a": 1, "constructor": 0}},
    ):
        with pytest.raises(GenUIValidationError):
            resolve_value(expr, state={})
    with pytest.raises(GenUIValidationError, match="步骤"):
        resolve_value({"$cond": True, "$then": 1, "$else": {"$toNumber": "2"}}, state={}, _budget=[1])

def saved_card_replay(steps, specs):
    return replay_event({
        "role": "assistant", "id": "m1", "content": "", "status": "completed",
        "execution_snapshot": {"steps": steps}, "ui_specs": specs,
    }, "request")
