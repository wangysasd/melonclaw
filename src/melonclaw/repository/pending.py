"""同一协程内复用短事务，禁止把连接交给子任务或跨图调用持有。"""
import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar

from sqlalchemy import String, delete, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from melonclaw.database.schema import (
    chat_conversations as c,
)
from melonclaw.database.schema import (
    chat_messages as m,
)
from melonclaw.database.schema import (
    conversation_pending_interactions as p,
)
from melonclaw.database.schema import (
    user_interactions as u,
)
from melonclaw.repository.accounts import business_write

_transaction = ContextVar("interaction_transaction", default=None)


@asynccontextmanager
async def interaction_write(storage):
    current = _transaction.get()
    if current and current[0] is storage and current[1] is asyncio.current_task():
        yield current[2]
        return
    async with business_write(storage) as conn:
        token = _transaction.set((storage, asyncio.current_task(), conn))
        try:
            yield conn
        finally:
            _transaction.reset(token)


async def clear_projection(conn, assistant_id):
    await conn.execute(delete(p).where(p.c.assistant_message_id == assistant_id))


async def accept_question(conn, interaction_id):
    await conn.execute(update(p).where(
        p.c.kind == "question", p.c.payload["interaction_id"].astext == str(interaction_id),
    ).values(phase="resuming"))


class PendingRepositoryMixin:
    interaction_transaction = interaction_write

    async def mark_cancellation_pending(self, conversation_id, assistant_id, request_id):
        async with interaction_write(self) as conn:
            await conn.execute(insert(p).values(
                conversation_id=conversation_id, assistant_message_id=assistant_id,
                request_id=request_id, phase="resuming", kind="question",
            ).on_conflict_do_nothing())

    async def pending_for_history(self, conversation_id, user_id):
        question = exists(select(1).select_from(u).where(
            u.c.conversation_id == p.c.conversation_id,
            u.c.assistant_message_id == p.c.assistant_message_id,
            u.c.user_id == user_id, u.c.status == "waiting",
            u.c.expires_at > func.now(),
            u.c.id.cast(String) == p.c.payload["interaction_id"].astext,
            u.c.interrupt_id == p.c.payload["interrupt_id"].astext,
        ))
        query = select(p).join(c, c.c.id == p.c.conversation_id).join(
            m, m.c.id == p.c.assistant_message_id,
        ).where(
            p.c.conversation_id == conversation_id, c.c.user_id == user_id, c.c.status == "active",
            p.c.phase == "waiting", m.c.conversation_id == conversation_id,
            m.c.role == "assistant", m.c.status == "interrupted",
            m.c.request_id == p.c.request_id,
            or_(p.c.kind == "approval", (p.c.kind == "question") & question),
        )
        async with self.engine.connect() as conn:
            return (await conn.execute(query)).mappings().first()

    async def put_projection(self, conversation_id, assistant_id, request_id, kind, payload):
        values = dict(assistant_message_id=assistant_id, request_id=request_id,
                      phase="waiting", kind=kind, payload=payload)
        async with interaction_write(self) as conn:
            await conn.execute(insert(p).values(conversation_id=conversation_id, **values)
                .on_conflict_do_update(index_elements=[p.c.conversation_id], set_=values))

    async def transition_approval(self, conversation_id, assistant_id, batch_id):
        async with interaction_write(self) as conn:
            result = await conn.execute(update(p).where(
                p.c.conversation_id == conversation_id, p.c.assistant_message_id == assistant_id,
                p.c.kind == "approval", p.c.phase == "waiting",
                p.c.payload["approval_batch_id"].astext == str(batch_id),
            ).values(phase="resuming"))
            return result.rowcount == 1

    async def reconciliation_candidates(self):
        async with self.engine.connect() as conn:
            return (await conn.execute(select(p, c.c.user_id).join(c).where(
                p.c.phase != "waiting", c.c.status == "active",
            ))).mappings().all()

    async def forget_projection(self, assistant_id):
        async with interaction_write(self) as conn:
            await clear_projection(conn, assistant_id)

    async def unfinished_answer(self, conversation_id, assistant_id):
        async with self.engine.connect() as conn:
            return await conn.scalar(select(u.c.id).where(
                u.c.conversation_id == conversation_id, u.c.assistant_message_id == assistant_id,
                u.c.status.in_(["accepted", "recovery_required"]),
            ).limit(1))
