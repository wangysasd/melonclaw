"""账户管理和身份修改的事务边界。"""
from __future__ import annotations

from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar

from sqlalchemy import delete, insert, select, text, update
from sqlalchemy.exc import IntegrityError

from melonclaw.database.schema import (
    chat_conversations,
    chat_messages,
    registration_verifications,
    task_runs,
    tasks,
    tenants,
    user_phones,
    users,
)
from melonclaw.repository.mappers import _now


class AccountConflict(ValueError):
    """存在活动请求或任务，无法修改身份归属。"""
    status_code = 409


# 只传递受信请求的身份断言，不持有连接，也不以此代替数据库授权。
_expected = ContextVar("account_identity", default=None)


@contextmanager
def account_identity(user):
    token = _expected.set((user.user_id, user.tenant_id, user.tenant_role))
    try:
        yield
    finally:
        _expected.reset(token)


async def shared_account_lock(conn):
    await conn.execute(text("SELECT pg_advisory_xact_lock_shared(hashtext(current_schema()), 741923)"))


async def check_current_account(storage, conn=None):
    identity = _expected.get()
    if identity is None:
        return
    user = await storage.get_user_context(identity[0], connection=conn)
    if not user or (user.user_id, user.tenant_id, user.tenant_role) != identity:
        raise AccountConflict("当前用户或租户已变化，请刷新页面。")


@asynccontextmanager
async def business_write(storage):
    """请求写入与账户管理排序。后台任务另按各自的运行令牌校验。"""
    async with storage.engine.begin() as conn:
        if _expected.get() is not None:
            await shared_account_lock(conn)
            await check_current_account(storage, conn)
        yield conn


def _public_account_user(row) -> dict:
    """管理员列表只带脱敏核验结果，不带号码摘要。"""

    verified = row["verification_id"] is not None and row["method"] == "sms_code"
    return {
        "user_id": row["user_id"],
        "user_name_zh": row["user_name_zh"],
        "tenant_id": row["tenant_id"],
        "tenant_role": row["tenant_role"],
        "tenant_status": row["tenant_status"],
        "created_at": row["created_at"],
        "tenant_name_zh": row["tenant_name_zh"],
        "tenant_enabled": row["tenant_enabled"],
        "phone_verified": verified,
        "phone_tail": row["phone_tail"] if verified else None,
        "verification_method": "短信验证码" if verified else None,
        "verified_at": row["verified_at"] if verified else None,
        "verification_id": row["verification_id"] if verified else None,
        "phone_bound": row["bound_at"] is not None,
        "bound_phone_tail": row["bound_phone_tail"],
        "phone_bound_at": row["bound_at"],
        "bound_verification_id": row["bound_verification_id"],
        "deleted_phone_tail": row["deleted_phone_tail"],
        "deleted_phone_bound_at": row["deleted_phone_bound_at"],
        "deleted_phone_verification_id": row["deleted_phone_verification_id"],
    }


class AccountRepositoryMixin:
    @asynccontextmanager
    async def account_guard(self, *, exclusive=False):
        """业务请求持共享锁；管理变更用非阻塞独占锁防止执行准备竞态。"""
        async with self.engine.begin() as conn:
            if exclusive:
                ok = (await conn.execute(text(
                    "SELECT pg_try_advisory_xact_lock(hashtext(current_schema()), 741923)"
                ))).scalar()
                if not ok:
                    raise AccountConflict("当前有请求正在执行，请稍后重试。")
            else:
                await shared_account_lock(conn)
            yield conn

    async def account_users(self, *, include_deleted: bool = False):
        visible = users.c.tenant_status == "active"
        if include_deleted:
            visible = users.c.tenant_status.in_(("active", "deleted"))
        query = select(
            users.c.user_id, users.c.user_name_zh, users.c.tenant_id,
            users.c.tenant_role, users.c.tenant_status, users.c.created_at,
            tenants.c.tenant_name_zh, tenants.c.enabled.label("tenant_enabled"),
            users.c.deleted_phone_tail, users.c.deleted_phone_bound_at,
            users.c.deleted_phone_verification_id,
            registration_verifications.c.verification_id,
            registration_verifications.c.method,
            registration_verifications.c.phone_tail,
            registration_verifications.c.verified_at,
            user_phones.c.phone_tail.label("bound_phone_tail"),
            user_phones.c.created_at.label("bound_at"),
            user_phones.c.verification_id.label("bound_verification_id"),
        ).join(tenants).outerjoin(
            registration_verifications,
            registration_verifications.c.user_id == users.c.user_id,
        ).outerjoin(user_phones, user_phones.c.user_id == users.c.user_id
        ).where(visible).order_by(users.c.user_id)
        async with self.engine.connect() as conn:
            return [_public_account_user(row) for row in (await conn.execute(query)).mappings()]

    async def account_tenants(self):
        async with self.engine.connect() as conn:
            return [dict(row) for row in (await conn.execute(
                select(tenants).order_by(tenants.c.tenant_id)
            )).mappings()]

    async def account_password(self, user_id, *, connection=None):
        if connection is None:
            async with self.engine.connect() as conn:
                return await self.account_password(user_id, connection=conn)
        return (await connection.execute(select(users.c.password_hash).where(
                users.c.user_id == user_id, users.c.tenant_status == "active",
            ))).scalar_one_or_none()

    async def _account_idle(self, conn, user_ids):
        if (await conn.execute(select(task_runs.c.id).where(
            task_runs.c.owner_user_id.in_(user_ids), task_runs.c.status.in_(["queued", "running"]),
        ).limit(1))).first():
            raise AccountConflict("用户还有排队或运行中的后台任务，请先等待任务结束。")
        active = select(chat_messages.c.id).join(chat_conversations).where(
            chat_conversations.c.user_id.in_(user_ids),
            chat_messages.c.role == "assistant",
            chat_messages.c.status.in_(["pending", "interrupted"]),
        ).limit(1)
        if (await conn.execute(active)).first():
            raise AccountConflict("用户还有运行中或等待审批／回答的任务，请先结束任务。")

    async def _pause_account_tasks(self, conn, user_ids, reason):
        await conn.execute(update(tasks).where(
            tasks.c.owner_user_id.in_(user_ids), tasks.c.status != "archived",
        ).values(status="paused", pause_reason=reason, next_run_at=None,
                 version=tasks.c.version + 1, updated_at=_now()))

    async def save_account_user(self, user_id, values, *, create=False):
        values = {**values, "updated_at": _now()}
        try:
            async with self.account_guard(exclusive=True) as conn:
                target = (await conn.execute(select(tenants.c.tenant_id).where(
                    tenants.c.tenant_id == values["tenant_id"], tenants.c.enabled.is_(True),
                ))).first()
                if not target:
                    raise ValueError("请选择启用中的租户。")
                if create:
                    await conn.execute(insert(users).values(
                        user_id=user_id, created_at=_now(), tenant_role="member", **values,
                    ))
                else:
                    old = (await conn.execute(select(users).where(
                        users.c.user_id == user_id, users.c.tenant_status == "active",
                    ))).mappings().first()
                    if not old:
                        raise ValueError("用户不存在。")
                    if old["tenant_id"] != values["tenant_id"]:
                        await self._account_idle(conn, [user_id])
                        await self._pause_account_tasks(conn, [user_id], "tenant_changed")
                        await self.knowledge_account_change(conn, user_id)
                    await conn.execute(update(users).where(users.c.user_id == user_id).values(**values))
        except IntegrityError as exc:
            raise ValueError("用户 ID 已存在，不能重复使用。") from exc

    async def delete_account_user(self, user_id):
        async with self.account_guard(exclusive=True) as conn:
            await self._account_idle(conn, [user_id])
            await self.knowledge_account_change(conn, user_id, deleting=True)
            await self._pause_account_tasks(conn, [user_id], "user_deleted")
            phone = (await conn.execute(select(
                user_phones.c.phone_tail, user_phones.c.created_at, user_phones.c.verification_id,
            ).where(user_phones.c.user_id == user_id))).first()
            result = await conn.execute(update(users).where(
                users.c.user_id == user_id, users.c.tenant_status == "active",
            ).values(tenant_status="deleted", updated_at=_now(),
                     deleted_phone_tail=phone.phone_tail if phone else None,
                     deleted_phone_bound_at=phone.created_at if phone else None,
                     deleted_phone_verification_id=phone.verification_id if phone else None))
            if not result.rowcount:
                raise ValueError("用户不存在。")
            await conn.execute(delete(user_phones).where(user_phones.c.user_id == user_id))

    async def set_account_password(self, user_id, password_hash):
        async with self.account_guard(exclusive=True) as conn:
            result = await conn.execute(update(users).where(
                users.c.user_id == user_id, users.c.tenant_status == "active",
            ).values(password_hash=password_hash, updated_at=_now()))
            if not result.rowcount:
                raise ValueError("用户不存在。")

    async def replace_account_password(self, user_id, old_hash, new_hash):
        async with self.account_guard(exclusive=True) as conn:
            result = await conn.execute(update(users).where(
                users.c.user_id == user_id, users.c.tenant_status == "active",
                users.c.password_hash == old_hash,
            ).values(password_hash=new_hash, updated_at=_now()))
            return bool(result.rowcount)

    async def set_account_name(self, user_id, user_name_zh):
        async with self.account_guard(exclusive=True) as conn:
            result = await conn.execute(update(users).where(
                users.c.user_id == user_id, users.c.tenant_status == "active",
            ).values(user_name_zh=user_name_zh, updated_at=_now()))
            if not result.rowcount:
                raise ValueError("用户不存在。")

    async def save_account_tenant(self, tenant_id, values, *, create=False):
        values = {**values, "updated_at": _now()}
        try:
            async with self.account_guard(exclusive=True) as conn:
                if create:
                    await conn.execute(insert(tenants).values(
                        tenant_id=tenant_id, created_at=_now(), **values,
                    ))
                else:
                    if not values["enabled"]:
                        ids = (await conn.execute(select(users.c.user_id).where(
                            users.c.tenant_id == tenant_id,
                        ))).scalars().all()
                        await self._account_idle(conn, ids)
                        await self._pause_account_tasks(conn, ids, "tenant_disabled")
                        for user_id in sorted(ids):
                            await self.knowledge_account_change(conn, user_id, suspending=True)
                    result = await conn.execute(update(tenants).where(
                        tenants.c.tenant_id == tenant_id,
                    ).values(**values))
                    if not result.rowcount:
                        raise ValueError("租户不存在。")
        except IntegrityError as exc:
            raise ValueError("租户 ID 或名称已存在。") from exc
