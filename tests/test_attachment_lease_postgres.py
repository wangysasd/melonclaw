"""过期、接管和删除均不得发布旧工作进程的文件。"""
import asyncio
import os
from uuid import UUID, uuid4

import pytest
from sqlalchemy import insert, update
from test_environment_api import environment_api

from melonclaw.database.schema import chat_attachments
from melonclaw.repository.mappers import _now


@pytest.mark.skipif(not os.getenv("MELONCLAW_TEST_DATABASE_URL"), reason="需要隔离 PostgreSQL")
@pytest.mark.parametrize("state", ["expired", "taken_over", "deleted", "cancelled"])
def test_late_parse_cannot_publish_or_fail_new_attempt(state):
    async def run():
        async with environment_api() as (_, repo):
            cid = UUID((await repo.create_conversation("alice", None))["id"])
            aid = uuid4()
            async with repo.engine.begin() as conn:
                await conn.execute(insert(chat_attachments).values(
                    id=aid, user_id="alice", owner_conversation_id=cid, original_name="a.pdf",
                    media_type="application/pdf", kind="pdf", size_bytes=1, sha256="0"*64,
                    parse_status="pending", created_at=_now(), updated_at=_now()))
            assert await repo.claim_attachment_parse(aid, "old", lease_seconds=60, max_attempts=3)
            async with repo.engine.begin() as conn:
                fields = {"parse_lease_expires_at": _now()}
                if state == "deleted":
                    fields = {"status": "deleted"}
                if state == "cancelled":
                    fields = {"parse_status": "pending", "parse_worker_id": None}
                await conn.execute(update(chat_attachments).where(chat_attachments.c.id == aid).values(**fields))
            if state == "taken_over":
                assert await repo.claim_attachment_parse(aid, "new", lease_seconds=60, max_attempts=3)
            before = await repo.get_attachment_record(aid)
            assert not await repo.renew_attachment_parse_lease(aid, "old", lease_seconds=60)
            assert not await repo.complete_attachment_parse(
                aid, "old", project_id=None, owner_conversation_id=cid, derived_size_bytes=1,
                workspace_max_bytes=100, publish_derived=lambda: pytest.fail("迟到文件被发布"))
            await repo.fail_attachment_parse(aid, "old", "late")
            assert await repo.get_attachment_record(aid) == before
    asyncio.run(run())
