"""GenUI recovery through real PostgreSQL transactions and LangGraph checkpoints."""

import asyncio
import os
from copy import deepcopy
from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from execution_frames import payload
from langchain_core.messages import AIMessage
from pydantic import PrivateAttr
from sqlalchemy import text
from test_environment_api import environment_api
from test_genui import Model, _display_chart_fixture, _interactive_dashboard_fixture
from test_langfuse_chat_postgres import chat_runtime

from melonclaw.agent import chat as agent_module
from melonclaw.core.genui_budget import compact_json_bytes
from melonclaw.core.user_input import USER_INPUT_CAPABILITY

pytestmark = pytest.mark.skipif(
    not os.getenv("MELONCLAW_TEST_DATABASE_URL"), reason="需要隔离 PostgreSQL 测试连接",
)


def calls(*items):
    return AIMessage(content="", tool_calls=[{"name": name, "id": call_id, "args": args} for name, call_id, args in items])


async def reject_card_commit(storage):
    async with storage.engine.begin() as connection:
        await connection.execute(text("""
            CREATE FUNCTION reject_genui_commit() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'synthetic deferred failure' USING ERRCODE = '23514'; END;
            $$
        """))
        await connection.execute(text("""
            CREATE CONSTRAINT TRIGGER reject_genui_commit AFTER UPDATE ON chat_messages
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
            WHEN (NEW.status = 'completed' AND NEW.ui_specs IS DISTINCT FROM OLD.ui_specs)
            EXECUTE FUNCTION reject_genui_commit()
        """))


def test_failed_commit_after_preview_preserves_only_the_committed_snapshot(monkeypatch, tmp_path):
    model = Model(responses=[
        calls(("find_tools", "load-sales", {"tool_names": ["render_ui"]})),
        calls(("render_ui", "sales-preview", _display_chart_fixture())),
        AIMessage(content="季度图展现了走势。"),
    ])
    monkeypatch.setattr(agent_module, "build_chat_model", lambda *args, **kwargs: model)

    async def run():
        async with environment_api() as (_, storage), chat_runtime(storage, tmp_path, None) as chat:
            chat.runtime.settings = replace(chat.runtime.settings, tool_pool_size=1)
            conversation = UUID((await chat.create_conversation("admin"))["id"])
            request_id = str(uuid4())
            execution = await chat.prepare_message(conversation, "admin", request_id, "画图")
            await reject_card_commit(storage)
            shown = False
            events = []
            async for frame in chat.stream_execution(execution):
                event = payload(frame)
                events.append(event)
                if event["type"] == "assistant_ui_spec" and event.get("ui_spec"):
                    shown = True
                    pending = await storage.get_visible_message(conversation, "admin", execution.assistant_message_id)
                    assert pending["status"] == "pending"
                    assert pending["ui_specs"] == []
            assert shown
            failure = next(event for event in events if event["type"] == "error")
            assert failure["error_code"] == "assistant_snapshot_save_failed"
            assert "synthetic deferred failure" not in failure["message"]
            assert not any(event["type"] == "completed" for event in events)
            saved = await chat.history(conversation, "admin", limit=10, before_seq=None)
            assert len(saved["items"]) == 2
            assert saved["items"][-1]["status"] == "failed"
            assert saved["items"][-1]["ui_specs"] == []
            replay = await chat.prepare_message(conversation, "admin", request_id, "画图")
            assert replay.replay_message["status"] == "failed"
            assert model.i == 0

    asyncio.run(run())


def test_cancellation_before_commit_saves_the_accepted_readonly_preview(monkeypatch, tmp_path):
    class WaitingModel(Model):
        _waiting: asyncio.Event = PrivateAttr(default_factory=asyncio.Event)

        async def _agenerate(self, messages, **kwargs):
            if self.i == 2:
                self._waiting.set()
                await asyncio.Event().wait()
            return await super()._agenerate(messages, **kwargs)

    model = WaitingModel(responses=[
        calls(("find_tools", "load-sales", {"tool_names": ["render_ui"]})),
        calls(("render_ui", "sales-preview", _interactive_dashboard_fixture())),
        AIMessage(content="尚未执行的分析。"),
    ])
    monkeypatch.setattr(agent_module, "build_chat_model", lambda *args, **kwargs: model)

    async def run():
        async with environment_api() as (_, storage), chat_runtime(storage, tmp_path, None) as chat:
            chat.runtime.settings = replace(chat.runtime.settings, tool_pool_size=1)
            conversation = UUID((await chat.create_conversation("admin"))["id"])
            execution = await chat.prepare_message(conversation, "admin", str(uuid4()), "画图")
            ready = asyncio.Event()

            async def consume():
                async for frame in chat.stream_execution(execution):
                    event = payload(frame)
                    if event["type"] == "assistant_ui_spec" and event.get("ui_spec"):
                        ready.set()

            task = asyncio.create_task(consume())
            await asyncio.wait_for(asyncio.gather(ready.wait(), model._waiting.wait()), timeout=10)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            saved = await chat.history(conversation, "admin", limit=10, before_seq=None)
            assert saved["items"][-1]["status"] == "cancelled"
            assert len(saved["items"][-1]["ui_specs"]) == 1

    asyncio.run(run())


@pytest.mark.parametrize("pause", ["approval", "question"])
def test_resuming_rebuilds_cards_and_attempt_limits(monkeypatch, tmp_path, pause):
    small = _display_chart_fixture()
    large = deepcopy(small)
    large["elements"]["metric_chart"]["props"]["sources"] = [
        {"id": str(index), "title": "样例", "quote": "数" * 860} for index in range(30)
    ]
    invalid = deepcopy(small)
    invalid["elements"]["metric_chart"]["props"]["rows"][0][1] = "120"
    first_card = large if pause == "approval" else small
    pause_call = (
        ("confirm_skill_install", "approval", {"draft_id": str(uuid4())}) if pause == "approval" else
        ("ask_user", "question", {"question": "是否保留图表？", "options": [
            {"id": "yes", "label": "保留"}, {"id": "no", "label": "不保留"},
        ]})
    )
    model = Model(responses=[
        calls(("find_tools", "load-sales", {"tool_names": ["render_ui"]})),
        calls(("render_ui", "before-one", deepcopy(first_card)), ("render_ui", "before-two", deepcopy(first_card)),
              ("render_ui", "before-invalid", invalid)),
        calls(pause_call),
        calls(("render_ui", "after-large", deepcopy(large))),
        calls(("render_ui", "after-small", deepcopy(small))),
        calls(("render_ui", "after-attempt-limit", deepcopy(small))),
        AIMessage(content="已保留可用的图表。"),
    ])
    monkeypatch.setattr(agent_module, "build_chat_model", lambda *args, **kwargs: model)

    async def run():
        async with environment_api() as (_, storage), chat_runtime(storage, tmp_path, None) as chat:
            chat.runtime.settings = replace(chat.runtime.settings, tool_pool_size=1)
            conversation = UUID((await chat.create_conversation("admin"))["id"])
            initial = await chat.prepare_message(conversation, "admin", str(uuid4()), "画图并等待确认",
                                                 capabilities=[USER_INPUT_CAPABILITY])
            events = [payload(event) async for event in chat.stream_execution(initial)]
            request = next(event["request"] for event in events if event["type"] == (
                "approval_required" if pause == "approval" else "user_input_required"
            ))
            saved = await storage.get_visible_message(conversation, "admin", initial.assistant_message_id)
            assert saved["status"] == "interrupted"
            before = saved["ui_specs"]
            assert len(before) == 2
            before_bytes = sum(map(compact_json_bytes, before))
            assert before_bytes > 150 * 1024 if pause == "approval" else before_bytes < 4 * 1024

            if pause == "approval":
                resumed, command = await chat.prepare_approval(
                    conversation, "admin", [{"type": "reject"}],
                    approval_batch_id=UUID(request["approval_batch_id"]), assistant_message_id=initial.assistant_message_id,
                )
            else:
                resumed, command, _ = await chat.prepare_user_input(
                    conversation, "admin", UUID(request["interaction_id"]), initial.assistant_message_id, str(uuid4()),
                    {"type": "batch", "answers": {"question-1": {"type": "option", "option_id": "yes"}}},
                )
            assert resumed.user_message_id == initial.user_message_id
            assert resumed.assistant_message_id == initial.assistant_message_id
            results = [payload(event) async for event in chat.stream_execution(resumed, agent_input=command)]
            final = next(event for event in results if event["type"] == "completed")
            tools = {item["call_id"]: item for step in final["execution_snapshot"]["steps"] for item in step["tool_calls"]}
            assert "GENUI_VALIDATION_ERROR" in tools["before-invalid"]["error"]
            allowed, denied = ("after-small", "after-large") if pause == "approval" else ("after-large", "after-small")
            assert "GENUI_BUDGET_EXCEEDED" in tools[denied]["error"]
            assert tools[allowed]["status"] == "completed"
            state = await resumed.agent.graph.aget_state(resumed.config)
            limit_message = next(item for item in state.values["messages"]
                                 if getattr(item, "tool_call_id", None) == "after-attempt-limit")
            assert limit_message.status == "error" and "GENUI_ATTEMPT_LIMIT_EXCEEDED" in limit_message.content
            assert "GENUI_ATTEMPT_LIMIT_EXCEEDED" in tools["after-attempt-limit"].get("error", ""), tools["after-attempt-limit"]
            final_cards = final["ui_specs"]
            assert len(final_cards) == 3
            assert {card["ui_id"]: card for card in final_cards[:2]} == {card["ui_id"]: card for card in before}
            assert compact_json_bytes(final["execution_snapshot"]["steps"]) <= 512 * 1024

    asyncio.run(run())


@pytest.mark.parametrize("same_request", [True, False])
def test_concurrent_ui_submissions_have_one_winner(monkeypatch, tmp_path, same_request):
    from melonclaw.repository import ConversationBusyError
    from melonclaw.services.errors import RequestInProgressError
    from melonclaw.services.genui_actions import UIActionSubmission

    model = Model(responses=[
        calls(("find_tools", "load", {"tool_names": ["render_ui"]})),
        calls(("render_ui", "card", _interactive_dashboard_fixture())),
        AIMessage(content="已生成"), AIMessage(content="已提交"),
    ])
    monkeypatch.setattr(agent_module, "build_chat_model", lambda *args, **kwargs: model)

    async def run():
        async with environment_api() as (_, storage), chat_runtime(storage, tmp_path, None) as chat:
            chat.runtime.settings = replace(chat.runtime.settings, tool_pool_size=1)
            conversation = UUID((await chat.create_conversation("admin"))["id"])
            first = await chat.prepare_message(conversation, "admin", str(uuid4()), "看板")
            events = [payload(e) async for e in chat.stream_execution(first)]
            card = next(e["ui_spec"] for e in events if e["type"] == "assistant_ui_spec")
            action = UIActionSubmission(
                source_assistant_message_id=first.assistant_message_id, ui_id=card["ui_id"],
                action_id="deep_analyze", payload={"region": "华东", "quarter": "Q3"},
            )
            req = str(uuid4())
            requests = [req, req if same_request else str(uuid4())]
            results = await asyncio.gather(*(
                chat.prepare_message(conversation, "admin", rid, "", ui_action=action) for rid in requests
            ), return_exceptions=True)
            winners = [r for r in results if not isinstance(r, BaseException)]
            assert len(winners) == 1
            winner = winners[0]
            completed = [payload(e) async for e in chat.stream_execution(winner)]
            assert any(e["type"] == "completed" for e in completed)
            assert any(isinstance(r, (ConversationBusyError, RequestInProgressError)) for r in results)
            replay = await chat.prepare_message(conversation, "admin", winner.request_id, "", ui_action=action)
            replay_events = [payload(e) async for e in chat.stream_execution(replay)]
            assert replay_events[0]["user_content"] == completed[0]["user_content"]
            _, rows, _ = await storage.list_messages(conversation, "admin", limit=10, before_seq=None)
            assert len(rows) == 4
    asyncio.run(run())
