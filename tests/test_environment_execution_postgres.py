"""真实聊天执行链路验证环境变量脱敏、审批与重放。"""

import asyncio
import json
import os
from uuid import UUID, uuid4

import pytest
from execution_frames import payload
from langchain_core.messages import AIMessage
from sqlalchemy import func, select
from test_environment_api import environment_api
from test_langfuse_chat_postgres import chat_runtime
from test_skill_refresh import ToolModel

from melonclaw.agent import chat as agent_module
from melonclaw.database.schema import environment_operations
from melonclaw.services.environment import environment_scope
from melonclaw.services.environment_chat import parse_environment_chat

pytestmark = pytest.mark.skipif(
    not os.getenv("MELONCLAW_TEST_DATABASE_URL"),
    reason="需要隔离 PostgreSQL 测试连接",
)


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize(
    ("user_id", "decision", "scope"),
    [
        ("admin", "approve", "global"),
        ("admin", "reject", "global"),
        ("alice", "approve", "user"),
        ("alice", "reject", "user"),
    ],
)
def test_chat_environment_lifecycle_uses_real_checkpoint_and_repository(
    monkeypatch, tmp_path, user_id, decision, scope, batch
):
    async def run():
        raw_value = f"synthetic-environment-secret-{user_id}"
        variable_name = f"CHAT_{user_id.upper()}_TOKEN"

        async with environment_api() as (_, storage):
            async with chat_runtime(storage, tmp_path, None) as chat:
                conversation = await chat.create_conversation(user_id)
                conversation_id = UUID(conversation["id"])
                request_id = str(uuid4())
                raw_message = f"设置环境变量 {variable_name}={raw_value}"
                if batch:
                    raw_message = ("请安装全部技能 https://skills.example/download?name=one\n"
                                   "并配置以下永久环境变量（已有则替换）\n"
                                   f"{variable_name}={raw_value}\n{variable_name}_SECOND={raw_value}-second")
                clean, draft = parse_environment_chat(
                    raw_message,
                    user_id=user_id,
                    conversation_id=str(conversation_id),
                    request_id=request_id,
                )
                assert raw_value not in clean

                user_context = await storage.get_user_context(user_id)
                assert environment_scope(user_context) == scope
                manifest = {
                    "draft_id": draft["id"],
                    "name": variable_name,
                    "scope": scope,
                    "action": "create",
                    "expected_version": None,
                    "replaces_value": True,
                    "enabled": True,
                    "description": "",
                    "impact": (
                        "系统共享，影响使用该共享变量的所有用户"
                        if scope == "global"
                        else "仅自己；停用或删除后自动使用可用共享配置"
                    ),
                }
                if batch:
                    item = {key: value for key, value in manifest.items() if key != "draft_id"}
                    manifest = {"draft_id": draft["id"], "scope": scope, "changes": [item, {**item, "name": variable_name + "_SECOND"}]}
                model = ToolModel(
                    responses=[
                        AIMessage(
                            content="",
                            tool_calls=[
                                {
                                    "name": "prepare_environment_change",
                                    "id": "prepare-env",
                                    "args": {"draft_id": draft["id"]},
                                }
                            ],
                        ),
                        AIMessage(
                            content="",
                            tool_calls=[
                                {
                                    "name": "confirm_environment_change",
                                    "id": "confirm-env",
                                    "args": {"change": manifest},
                                }
                            ],
                        ),
                        AIMessage(content="已完成环境变量设置请求。"),
                    ]
                )
                monkeypatch.setattr(agent_module, "build_chat_model", lambda *args, **kwargs: model)

                prepared = await chat.prepare_message(
                    conversation_id,
                    user_id,
                    request_id,
                    raw_message,
                    model_id="offline",
                )
                assert prepared.content == clean
                assert raw_value not in prepared.content
                assert await storage.effective_environment(user_id) == {}

                pending_events = [payload(event) async for event in chat.stream_execution(prepared)]
                approval_event = next(
                    event for event in pending_events if event["type"] == "approval_required"
                )
                assert raw_value not in json.dumps(pending_events, ensure_ascii=False)
                approval = approval_event["request"]
                for _ in range(2):
                    assert (await chat.history(conversation_id, user_id, limit=10, before_seq=None))["pending_approval"] == approval
                operation = await storage.environment_operation(
                    draft["id"], user_id, str(conversation_id)
                )
                assert operation["status"] == "prepared"
                assert operation["manifest"]["scope"] == scope
                assert await storage.effective_environment(user_id) == {}

                _, messages, _ = await storage.list_messages(
                    conversation_id, user_id, limit=10, before_seq=None
                )
                assert len(messages) == 2
                assert all(
                    raw_value not in json.dumps(item, ensure_ascii=False) for item in messages
                )
                checkpoint = await prepared.agent.graph.aget_state(prepared.config)
                assert raw_value not in str(checkpoint)

                resumed, command = await chat.prepare_approval(
                    conversation_id,
                    user_id,
                    [{"type": decision}],
                    approval_batch_id=UUID(approval["approval_batch_id"]),
                    assistant_message_id=UUID(approval["assistant_message_id"]),
                )
                from melonclaw.repository import ConversationBusyError
                with pytest.raises(ConversationBusyError):
                    await chat.prepare_approval(
                        conversation_id, user_id, [{"type": decision}],
                        approval_batch_id=UUID(approval["approval_batch_id"]),
                        assistant_message_id=UUID(approval["assistant_message_id"]),
                    )
                if decision == "approve":
                    assert await storage.effective_environment(user_id) == {}
                    staged = await storage.environment_operation(
                        draft["id"], user_id, str(conversation_id)
                    )
                    assert staged["status"] == "prepared" and staged["payload"] is not None
                else:
                    async with storage.engine.connect() as conn:
                        rejected = dict(
                            (
                                await conn.execute(
                                    select(environment_operations).where(
                                        environment_operations.c.id == UUID(draft["id"]),
                                        environment_operations.c.user_id == user_id,
                                        environment_operations.c.conversation_id == conversation_id,
                                    )
                                )
                            )
                            .mappings()
                            .one()
                        )
                    assert rejected["status"] == "rejected" and rejected["payload"] is None

                resumed_events = [
                    payload(event) async for event in chat.stream_execution(resumed, agent_input=command)
                ]
                assert resumed_events[-1]["type"] == "done"
                all_events = pending_events + resumed_events
                assert raw_value not in json.dumps(all_events, ensure_ascii=False)

                effective = await storage.effective_environment(user_id)
                if decision == "approve":
                    assert effective[variable_name] == raw_value
                    if batch:
                        assert effective[variable_name + "_SECOND"] == raw_value + "-second"
                    committed = await storage.environment_operation(
                        draft["id"], user_id, str(conversation_id)
                    )
                    assert committed["status"] == "committed"
                    assert committed["payload"] is None
                else:
                    assert variable_name not in effective
                    async with storage.engine.connect() as conn:
                        rejected = dict(
                            (
                                await conn.execute(
                                    select(environment_operations).where(
                                        environment_operations.c.id == UUID(draft["id"]),
                                        environment_operations.c.user_id == user_id,
                                        environment_operations.c.conversation_id == conversation_id,
                                    )
                                )
                            )
                            .mappings()
                            .one()
                        )
                    assert rejected["status"] == "rejected" and rejected["payload"] is None

                _, final_messages, _ = await storage.list_messages(
                    conversation_id, user_id, limit=10, before_seq=None
                )
                assert len(final_messages) == 2
                assert all(
                    raw_value not in json.dumps(item, ensure_ascii=False) for item in final_messages
                )
                final_checkpoint = await prepared.agent.graph.aget_state(prepared.config)
                assert raw_value not in str(final_checkpoint)

                # The same request replays its stored result and does not stage
                # or execute the environment mutation a second time.
                replay = await chat.prepare_message(
                    conversation_id,
                    user_id,
                    request_id,
                    raw_message,
                    model_id="offline",
                )
                replay_events = [payload(event) async for event in chat.stream_execution(replay)]
                assert any(event.get("replayed") for event in replay_events)
                assert len(await storage.list_environment(user_id)) == int(decision == "approve") * (2 if batch else 1)
                async with storage.engine.connect() as conn:
                    operation_count = await conn.scalar(
                        select(func.count())
                        .select_from(environment_operations)
                        .where(environment_operations.c.user_id == user_id)
                    )
                assert operation_count == 1

    asyncio.run(run())


def test_pause_failure_restart_read_only_and_abandoned_receipt(monkeypatch, tmp_path):
    from sqlalchemy import event, update
    from test_user_input import question_payload

    from melonclaw.database.schema import conversation_pending_interactions as p
    from melonclaw.services.execution_finalize import release_execution
    from melonclaw.services.pending import reconcile_pending

    async def run():
        uid = "alice"
        async with environment_api() as (_, storage):
            async with chat_runtime(storage, tmp_path, None) as chat:
                cid = UUID((await chat.create_conversation(uid))["id"])
                model = ToolModel(responses=[AIMessage(content="", tool_calls=[{
                    "name": "ask_user", "id": "ask-once", "args": {"questions": question_payload()["questions"]},
                }]), AIMessage(content="完成")])
                monkeypatch.setattr(agent_module, "build_chat_model", lambda *args, **kwargs: model)
                original = storage.put_projection
                attempts = 0
                async def fail_once(*args):
                    nonlocal attempts
                    attempts += 1
                    if attempts == 1:
                        raise RuntimeError("injected")
                    await original(*args)
                monkeypatch.setattr(storage, "put_projection", fail_once)
                turn = await chat.prepare_message(cid, uid, str(uuid4()), "请提问", "offline", capabilities=["user_input_v1"])
                events = [payload(e)["type"] async for e in chat.stream_execution(turn)]
                assert "error" in events and attempts == 2
                card = (await storage.pending_for_history(cid, uid))["payload"]
                async with storage.engine.begin() as conn:
                    await conn.execute(update(p).where(p.c.conversation_id == cid)
                                       .values(phase="reconcile", kind=None, payload=None))
            async with chat_runtime(storage, tmp_path, None) as chat:
                await reconcile_pending(chat.runtime, chat.conversations)
                import httpx
                from test_environment_api import login

                from melonclaw.api.app import create_app
                app = create_app()
                app.state.chat = chat
                calls = []
                def count(conn, cursor, statement, *args):
                    calls.append(statement.split()[0].upper())
                event.listen(storage.engine.sync_engine, "before_cursor_execute", count)
                with monkeypatch.context() as patch:
                    async def forbidden(*args, **kwargs):
                        raise AssertionError("history built agent")
                    patch.setattr(chat.runtime, "agent_for_conversation", forbidden)
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
                        await login(client, uid)
                        calls.clear()
                        for _ in range(2):
                            reply = await client.get(f"/api/conversations/{cid}/messages", params={"user_id": uid})
                            assert reply.status_code == 200
                            assert reply.json()["pending_interaction"] == card
                event.remove(storage.engine.sync_engine, "before_cursor_execute", count)
                assert set(calls) == {"SELECT"}
                print("two_history_selects", len(calls))
                from sqlalchemy import func

                from melonclaw.database.schema import user_interactions
                async with storage.engine.begin() as conn:
                    await conn.execute(update(user_interactions).where(user_interactions.c.conversation_id == cid)
                                       .values(expires_at=func.now()))
                assert (await chat.history(cid, uid, limit=10, before_seq=None))["pending_interaction"] is None
                async with storage.engine.begin() as conn:
                    from datetime import datetime
                    await conn.execute(update(user_interactions).where(user_interactions.c.conversation_id == cid)
                                       .values(expires_at=datetime.fromisoformat(card["expires_at"])))
                prepared, _, _ = await chat.prepare_user_input(
                    cid, uid, UUID(card["interaction_id"]), UUID(card["assistant_message_id"]),
                    str(uuid4()), {"type": "cancelled"},
                )
                assert await storage.pending_for_history(cid, uid) is None
                await release_execution(storage, prepared)
                await reconcile_pending(chat.runtime, chat.conversations)
                page = await chat.history(cid, uid, limit=10, before_seq=None)
                assert page["pending_interaction"] is None
                assert await storage.get_recovery_required_interaction(cid, uid)
    asyncio.run(run())


def test_real_warm_agent_reuses_identity_and_performs_no_resource_queries(monkeypatch, tmp_path):
    from sqlalchemy import event

    from melonclaw.services import runtime

    async def run():
        async with environment_api() as (_, storage):
            async with chat_runtime(storage, tmp_path, None) as chat:
                conversation = await chat.create_conversation("alice")
                user = await storage.get_user_context("alice")
                monkeypatch.setattr(agent_module, "build_chat_model", lambda *a, **kw: ToolModel(responses=[AIMessage(content="ok")]))
                async def build():
                    return await chat.runtime.agent_for_conversation(conversation, None, "offline", user_context=user)
                first = await build()
                calls = []
                def count(conn, cursor, statement, *args):
                    calls.append(statement.split()[0])
                async def forbidden(*args, **kwargs):
                    raise AssertionError("warm hit rebuilt a resource")
                event.listen(storage.engine.sync_engine, "before_cursor_execute", count)
                monkeypatch.setattr(runtime, "skill_snapshot", forbidden)
                monkeypatch.setattr(chat.runtime, "resolve_model", forbidden)
                monkeypatch.setattr(chat.runtime.mcp_tool_cache, "get_or_discover", forbidden)
                for _ in range(100):
                    assert await build() is first
                event.remove(storage.engine.sync_engine, "before_cursor_execute", count)
                assert not calls
    asyncio.run(run())


def test_jwt_question_sse_resume_and_replay(monkeypatch, tmp_path):
    """真实鉴权、图和持久化。只替换模型，不绕过 HTTP 恢复协议。"""
    import httpx
    from test_environment_api import login
    from test_user_input import answer_for, question_payload

    from melonclaw.api.app import create_app

    def frames(response):
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        data = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        assert data[-1]["type"] == "done" or data[-1].get("kind") == "user_input_required"
        for frame in data:
            if frame["type"] != "user_input_accepted":
                assert payload(frame)["type"] != "error"
        return data

    async def exercise(client, cid):
        await login(client, "alice")
        base = f"/api/conversations/{cid}"
        query = {"user_id": "alice"}

        async def history():
            response = await client.get(f"{base}/messages", params=query)
            assert response.status_code == 200
            return response.json()

        message = {
            **query, "request_id": str(uuid4()), "content": "请提问",
            "model_id": "offline", "capabilities": ["user_input_v1"],
        }
        first = frames(await client.post(f"{base}/messages", json=message))
        assert first[-1]["kind"] == "user_input_required"
        paused = await history()
        card = paused["pending_interaction"]
        decision = {
            **query, "interaction_id": card["interaction_id"],
            "assistant_message_id": card["assistant_message_id"],
            "decision_request_id": str(uuid4()),
        }
        invalid = {"type": "batch", "answers": {"question-1": {"type": "option", "option_id": "forged"}}}
        rejected = await client.post(f"{base}/user-input", json={**decision, "answer": invalid})
        assert rejected.status_code == 422
        assert await history() == paused

        answer = answer_for(question_payload(), {"type": "option", "option_id": "local"})
        submission = {**decision, "answer": answer}
        resumed = frames(await client.post(f"{base}/user-input", json=submission))
        assert resumed[0] == {
            "type": "user_input_accepted", "interaction_id": decision["interaction_id"],
            "assistant_message_id": decision["assistant_message_id"],
            "decision_request_id": decision["decision_request_id"],
        }
        assert resumed[-1]["type"] == "done"
        assert resumed[1]["run_id"] != first[0]["run_id"]
        completed = await history()
        assert completed["pending_interaction"] is None
        assert len(completed["items"]) == 2
        assert completed["items"][-1]["content"] == "完成"
        repeated = frames(await client.post(f"{base}/user-input", json=submission))
        assert repeated == [resumed[0], {"type": "done", "terminal_reason": "already_accepted"}]
        replay = frames(await client.post(f"{base}/messages", json=message))
        assert replay[-2]["kind"] == "completed"
        assert replay[-2]["payload"]["execution_snapshot"] == completed["items"][-1]["execution_snapshot"]
        assert await history() == completed

    async def run():
        async with environment_api() as (_, storage):
            async with chat_runtime(storage, tmp_path, None) as chat:
                cid = (await chat.create_conversation("alice"))["id"]
                model = ToolModel(responses=[
                    AIMessage(content="", tool_calls=[{
                        "name": "ask_user", "id": "ask-once",
                        "args": {"questions": question_payload()["questions"]},
                    }]),
                    AIMessage(content="完成"),
                ])
                monkeypatch.setattr(agent_module, "build_chat_model", lambda *args, **kwargs: model)
                app = create_app()
                app.state.chat = chat
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
                    await exercise(client, cid)

    asyncio.run(run())
