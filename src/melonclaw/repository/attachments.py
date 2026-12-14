"""附件业务数据和消息关系的原子持久化操作。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import and_, func, insert, select, text, update
from sqlalchemy.exc import IntegrityError

from melonclaw.database.schema import (
    chat_attachments,
    chat_conversations,
    chat_message_attachments,
    chat_messages,
)
from melonclaw.repository.accounts import business_write
from melonclaw.repository.errors import (
    AttachmentError,
    AttachmentInUseError,
    AttachmentNotFoundError,
    AttachmentQuotaError,
    AttachmentStateError,
    ConversationNotFoundError,
)
from melonclaw.repository.mappers import _as_iso, _conversation_title, _message_dict, _now
from melonclaw.repository.models import PreparedMessagePair
from melonclaw.repository.projects import lock_active_project


def _attachment_dict(row: Any) -> dict[str, Any]:
    """把数据库行转换为不含物理路径的附件元数据。"""

    return {
        "attachment_id": str(row["id"]),
        "file_name": str(row["original_name"]),
        "media_type": str(row["media_type"]),
        "kind": str(row["kind"]),
        "size_bytes": int(row["size_bytes"]),
        "derived_size_bytes": int(row["derived_size_bytes"]),
        "sha256": str(row["sha256"]),
        "status": str(row["status"]),
        "parse_status": str(row["parse_status"]),
        "parse_error_code": row["parse_error_code"],
        "expires_at": _as_iso(row["expires_at"]) if row["expires_at"] else None,
        "created_at": _as_iso(row["created_at"]),
    }


def _summary(row: dict[str, Any]) -> dict[str, Any]:
    return {
        key: row[key]
        for key in (
            "attachment_id",
            "file_name",
            "media_type",
            "kind",
            "size_bytes",
            "parse_status",
            "parse_error_code",
        )
        if key in row
    }


def _scope_condition(project_id: UUID | None, conversation_id: UUID | None):
    if project_id is not None:
        return chat_attachments.c.project_id == project_id
    if conversation_id is not None:
        return chat_attachments.c.owner_conversation_id == conversation_id
    raise ValueError("附件必须属于项目或普通会话。")


def _require_parsed_attachment(row: Any) -> None:
    status = row["parse_status"]
    if status == "processed":
        return
    if status == "not_required" and row["kind"] == "image":
        raise AttachmentStateError("图片尚未识别文字。", "attachment_ocr_required")
    if status in {"pending", "processing"}:
        raise AttachmentStateError("附件仍在解析，请稍候再发送。", "attachment_parsing_in_progress")
    raise AttachmentStateError("附件解析失败，请重新解析。", "attachment_parse_failed")


class AttachmentRepositoryMixin:
    """由 BusinessRepository 继承的附件 CRUD、claim 和绑定事务。"""

    async def list_workspace_attachments(
        self, user_id: str, project_id: UUID | None, conversation_id: UUID | None,
        query: str, sort: str, offset: int, limit: int,
    ) -> dict[str, Any]:
        conditions = [
            chat_attachments.c.user_id == user_id,
            _scope_condition(project_id, conversation_id),
            chat_attachments.c.status.not_in(["deleted", "expired"]),
            (chat_attachments.c.expires_at.is_(None) | (chat_attachments.c.expires_at > _now())),
            chat_attachments.c.original_name.icontains(query, autoescape=True),
        ]
        order = chat_attachments.c.updated_at.desc() if sort == "modified" else func.lower(chat_attachments.c.original_name)
        async with self.engine.connect() as connection:
            rows = (await connection.execute(
                select(chat_attachments).where(and_(*conditions))
                .order_by(order, chat_attachments.c.id).offset(offset).limit(limit + 1),
            )).mappings().all()
        return {"items": [{**_attachment_dict(row), "modified_at": _as_iso(row["updated_at"])} for row in rows[:limit]],
                "next_offset": offset + limit if len(rows) > limit else None}

    async def create_attachment(
        self,
        *,
        attachment_id: UUID,
        user_id: str,
        project_id: UUID | None,
        owner_conversation_id: UUID | None,
        original_name: str,
        media_type: str,
        kind: str,
        size_bytes: int,
        sha256: str,
        client_request_id: str | None,
        expires_at: datetime,
        workspace_max_bytes: int,
    ) -> dict[str, Any]:
        timestamp = _now()
        parse_status = "not_required" if kind in {"image", "archive"} else "pending"
        async with business_write(self) as connection:
            await self._lock_attachment_scope(
                connection, project_id, owner_conversation_id
            )
            if owner_conversation_id is not None:
                ordinary = await connection.scalar(
                    select(chat_conversations.c.id).where(
                        chat_conversations.c.id == owner_conversation_id,
                        chat_conversations.c.user_id == user_id,
                        chat_conversations.c.project_id.is_(None),
                        chat_conversations.c.status == "active",
                    )
                )
                if ordinary is None:
                    raise AttachmentNotFoundError()
            total = await connection.scalar(
                select(
                    func.coalesce(
                        func.sum(
                            chat_attachments.c.size_bytes
                            + chat_attachments.c.derived_size_bytes
                        ),
                        0,
                    )
                ).where(
                    and_(
                        _scope_condition(project_id, owner_conversation_id),
                        chat_attachments.c.storage_purged_at.is_(None),
                    )
                )
            )
            if int(total or 0) + size_bytes > workspace_max_bytes:
                raise AttachmentQuotaError()
            try:
                result = await connection.execute(
                    insert(chat_attachments)
                    .values(
                        id=attachment_id,
                        user_id=user_id,
                        project_id=project_id,
                        owner_conversation_id=owner_conversation_id,
                        original_name=original_name,
                        media_type=media_type,
                        kind=kind,
                        size_bytes=size_bytes,
                        derived_size_bytes=0,
                        sha256=sha256,
                        status="staged",
                        parse_status=parse_status,
                        parse_attempts=0,
                        client_request_id=client_request_id,
                        created_at=timestamp,
                        updated_at=timestamp,
                        expires_at=expires_at,
                    )
                    .returning(chat_attachments)
                )
            except IntegrityError:
                # 调用方会重新查询并按服务端指纹比较；这里不吞唯一约束冲突。
                raise
            row = result.mappings().first()
        if row is None:
            raise AttachmentError("附件登记失败。", "attachment_storage_error", 503)
        return _attachment_dict(row)

    async def find_attachment_upload(
        self,
        user_id: str,
        project_id: UUID | None,
        owner_conversation_id: UUID | None,
        client_request_id: str,
    ) -> dict[str, Any] | None:
        query = select(chat_attachments).where(
            and_(
                chat_attachments.c.user_id == user_id,
                _scope_condition(project_id, owner_conversation_id),
                chat_attachments.c.client_request_id == client_request_id,
            )
        )
        async with self.engine.connect() as connection:
            row = (await connection.execute(query)).mappings().first()
        return _attachment_dict(row) if row else None

    async def get_attachment(self, attachment_id: UUID) -> dict[str, Any] | None:
        async with self.engine.connect() as connection:
            row = (
                await connection.execute(
                    select(chat_attachments).where(chat_attachments.c.id == attachment_id)
                )
            ).mappings().first()
        return _attachment_dict(row) if row else None

    async def get_attachment_record(self, attachment_id: UUID) -> dict[str, Any] | None:
        async with self.engine.connect() as connection:
            row = (
                await connection.execute(
                    select(chat_attachments).where(chat_attachments.c.id == attachment_id)
                )
            ).mappings().first()
        return dict(row) if row else None

    async def get_attachment_record_for_user(
        self,
        attachment_id: UUID,
        user_id: str,
    ) -> dict[str, Any] | None:
        async with self.engine.connect() as connection:
            row = (
                await connection.execute(
                    select(chat_attachments).where(
                        and_(
                            chat_attachments.c.id == attachment_id,
                            chat_attachments.c.user_id == user_id,
                            chat_attachments.c.status.not_in(["deleted", "expired"]),
                        )
                    )
                )
            ).mappings().first()
        return dict(row) if row else None

    async def get_attachment_for_user(
        self,
        attachment_id: UUID,
        user_id: str,
        *,
        project_id: UUID | None = None,
        owner_conversation_id: UUID | None = None,
    ) -> dict[str, Any] | None:
        conditions = [
            chat_attachments.c.id == attachment_id,
            chat_attachments.c.user_id == user_id,
            chat_attachments.c.status.not_in(["deleted", "expired"]),
        ]
        if project_id is not None:
            conditions.append(chat_attachments.c.project_id == project_id)
        if owner_conversation_id is not None:
            conditions.append(
                chat_attachments.c.owner_conversation_id == owner_conversation_id
            )
        async with self.engine.connect() as connection:
            row = (await connection.execute(select(chat_attachments).where(and_(*conditions)))).mappings().first()
        return _attachment_dict(row) if row else None

    async def list_attachments_for_message(
        self,
        message_id: UUID,
    ) -> list[dict[str, Any]]:
        query = (
            select(chat_attachments, chat_message_attachments.c.ordinal)
            .join(
                chat_message_attachments,
                chat_message_attachments.c.attachment_id == chat_attachments.c.id,
            )
            .where(chat_message_attachments.c.message_id == message_id)
            .order_by(chat_message_attachments.c.ordinal.asc())
        )
        async with self.engine.connect() as connection:
            rows = (await connection.execute(query)).mappings().all()
        return [_attachment_dict(row) for row in rows]

    async def attachment_records_for_message(self, message_id: UUID) -> list[dict[str, Any]]:
        query = (
            select(chat_attachments, chat_messages.c.display_metadata["ocr_attachment_ids"].label("ocr_ids"))
            .join(
                chat_message_attachments,
                chat_message_attachments.c.attachment_id == chat_attachments.c.id,
            )
            .join(chat_messages, chat_message_attachments.c.message_id == chat_messages.c.id)
            .where(chat_message_attachments.c.message_id == message_id)
            .order_by(chat_message_attachments.c.ordinal.asc())
        )
        async with self.engine.connect() as connection:
            rows = (await connection.execute(query)).mappings().all()
        return [dict(row, use_ocr=str(row["id"]) in (row["ocr_ids"] or [])) for row in rows]

    async def list_attachment_parse_queue(self) -> list[dict[str, Any]]:
        query = select(chat_attachments.c.id, chat_attachments.c.kind, chat_attachments.c.original_name).where(
            chat_attachments.c.status.in_(["staged", "attached"]),
            chat_attachments.c.parse_status.in_(["pending", "processing"]),
        )
        async with self.engine.connect() as connection:
            rows = (await connection.execute(query)).mappings().all()
        return [dict(row) for row in rows]

    async def interrupt_attachment_parses(self, attachment_ids: Sequence[UUID]) -> None:
        async with business_write(self) as connection:
            await connection.execute(
                update(chat_attachments).where(
                    chat_attachments.c.id.in_(attachment_ids),
                    chat_attachments.c.parse_status.in_(["pending", "processing"]),
                ).values(parse_status="failed", parse_error_code="attachment_parse_interrupted",
                         parse_worker_id=None, parse_lease_expires_at=None, updated_at=_now())
            )

    async def list_attachments_for_messages(
        self,
        message_ids: Sequence[UUID],
    ) -> dict[UUID, list[dict[str, Any]]]:
        if not message_ids:
            return {}
        query = (
            select(chat_message_attachments.c.message_id, chat_attachments)
            .join(
                chat_attachments,
                chat_attachments.c.id == chat_message_attachments.c.attachment_id,
            )
            .where(chat_message_attachments.c.message_id.in_(list(message_ids)))
            .order_by(
                chat_message_attachments.c.message_id,
                chat_message_attachments.c.ordinal,
            )
        )
        async with self.engine.connect() as connection:
            rows = (await connection.execute(query)).mappings().all()
        result: dict[UUID, list[dict[str, Any]]] = {}
        for row in rows:
            result.setdefault(UUID(str(row["message_id"])), []).append(_attachment_dict(row))
        return result

    async def delete_staged_attachment(
        self,
        attachment_id: UUID,
        user_id: str,
    ) -> dict[str, Any]:
        async with business_write(self) as connection:
            result = await connection.execute(
                select(chat_attachments)
                .where(
                    and_(
                        chat_attachments.c.id == attachment_id,
                        chat_attachments.c.user_id == user_id,
                    )
                )
                .with_for_update()
            )
            row = result.mappings().first()
            if row is None or row["status"] in {"deleted", "expired"}:
                raise AttachmentNotFoundError()
            if row["status"] != "staged":
                raise AttachmentInUseError()
            related = await connection.scalar(
                select(func.count())
                .select_from(chat_message_attachments)
                .where(chat_message_attachments.c.attachment_id == attachment_id)
            )
            if int(related or 0) > 0:
                raise AttachmentInUseError()
            updated = await connection.execute(
                update(chat_attachments)
                .where(chat_attachments.c.id == attachment_id)
                .values(status="deleted", updated_at=_now())
                .returning(chat_attachments)
            )
            row = updated.mappings().first()
        if row is None:
            raise AttachmentNotFoundError()
        return _attachment_dict(row)

    async def reset_attachment_parse(
        self,
        attachment_id: UUID,
        user_id: str,
    ) -> dict[str, Any] | None:
        """重置已失败的本地解析，由原后台队列领取。"""

        now = _now()
        async with business_write(self) as connection:
            row = (
                await connection.execute(
                    select(chat_attachments)
                    .where(
                        and_(
                            chat_attachments.c.id == attachment_id,
                            chat_attachments.c.user_id == user_id,
                        )
                    )
                    .with_for_update()
                )
            ).mappings().first()
            if row is None or row["status"] in {"deleted", "expired"}:
                return None
            if row["status"] != "staged":
                raise AttachmentInUseError()
            parse_status = row["parse_status"]
            if parse_status in {"processed", "not_required"}:
                raise AttachmentStateError(
                    "该附件无需重新解析。", "attachment_parse_not_retryable"
                )
            if parse_status == "failed":
                row = (
                    await connection.execute(
                        update(chat_attachments)
                        .where(chat_attachments.c.id == attachment_id)
                        .values(
                            parse_status="pending",
                            parse_error_code=None,
                            parse_worker_id=None,
                            parse_lease_expires_at=None,
                            parse_attempts=0,
                            updated_at=now,
                        )
                        .returning(chat_attachments)
                    )
                ).mappings().first()
        return _attachment_dict(row) if row else None

    async def mark_storage_purged(self, attachment_id: UUID) -> None:
        async with business_write(self) as connection:
            await connection.execute(
                update(chat_attachments)
                .where(chat_attachments.c.id == attachment_id)
                .values(storage_purged_at=_now(), updated_at=_now())
            )

    async def claim_expired_attachments(self, *, limit: int = 100) -> list[dict[str, Any]]:
        """以行锁抢占可清理的 staged 附件，并将其标记为 expired。"""

        now = _now()
        relation_exists = select(chat_message_attachments.c.attachment_id).where(
            chat_message_attachments.c.attachment_id == chat_attachments.c.id
        )
        async with business_write(self) as connection:
            result = await connection.execute(
                select(chat_attachments)
                .where(
                    and_(
                        chat_attachments.c.status == "staged",
                        chat_attachments.c.expires_at.is_not(None),
                        chat_attachments.c.expires_at < now,
                        chat_attachments.c.storage_purged_at.is_(None),
                        ~relation_exists.exists(),
                    )
                )
                .order_by(chat_attachments.c.expires_at)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
            rows = result.mappings().all()
            if not rows:
                return []
            ids = [row["id"] for row in rows]
            await connection.execute(
                update(chat_attachments)
                .where(chat_attachments.c.id.in_(ids))
                .values(status="expired", updated_at=now)
            )
        return [dict(row) for row in rows]

    async def claim_attachment_parse(
        self,
        attachment_id: UUID,
        worker_id: str,
        *,
        lease_seconds: int,
        max_attempts: int,
        on_request: bool = False,
    ) -> dict[str, Any] | None:
        now = _now()
        async with business_write(self) as connection:
            result = await connection.execute(
                select(chat_attachments)
                .where(chat_attachments.c.id == attachment_id)
                .with_for_update()
            )
            row = result.mappings().first()
            if row is None or row["status"] not in ("staged", "attached"):
                return None
            if row["expires_at"] is not None and row["expires_at"] <= now:
                return None
            if row["status"] == "attached" and not (on_request and row["kind"] == "image"):
                return None
            eligible = row["parse_status"] == "pending" or (
                row["parse_status"] == "processing"
                and row["parse_lease_expires_at"] is not None
                and row["parse_lease_expires_at"] <= now
            )
            retry = on_request and (
                row["parse_status"] == "failed"
                or (row["kind"] == "image" and row["parse_status"] == "not_required")
                or (eligible and row["parse_status"] == "processing")
            )
            if not (eligible or retry):
                return None
            attempts = 0 if retry else int(row["parse_attempts"])
            if attempts >= max_attempts:
                await connection.execute(
                    update(chat_attachments)
                    .where(chat_attachments.c.id == attachment_id)
                    .values(
                        parse_status="failed",
                        parse_error_code="parse_stale",
                        parse_worker_id=None,
                        parse_lease_expires_at=None,
                        updated_at=now,
                    )
                )
                return None
            claimed = await connection.execute(
                update(chat_attachments)
                .where(chat_attachments.c.id == attachment_id)
                .values(
                    parse_status="processing",
                    parse_error_code=None,
                    parse_worker_id=worker_id,
                    parse_lease_expires_at=now + timedelta(seconds=lease_seconds),
                    parse_attempts=attempts + 1,
                    updated_at=now,
                )
                .returning(chat_attachments)
            )
            claimed_row = claimed.mappings().first()
        return dict(claimed_row) if claimed_row else None

    async def complete_attachment_parse(
        self,
        attachment_id: UUID,
        worker_id: str,
        *,
        project_id: UUID | None,
        owner_conversation_id: UUID | None,
        derived_size_bytes: int,
        workspace_max_bytes: int,
        publish_derived: Callable[[], Any],
    ) -> bool:
        async with business_write(self) as connection:
            await self._lock_attachment_scope(connection, project_id, owner_conversation_id)
            result = await connection.execute(
                select(chat_attachments)
                .where(chat_attachments.c.id == attachment_id)
                .with_for_update()
            )
            row = result.mappings().first()
            if (
                row is None or row["status"] not in ("staged", "attached")
                or row["parse_status"] != "processing" or row["parse_worker_id"] != worker_id
                or row["parse_lease_expires_at"] is None or row["parse_lease_expires_at"] <= _now()
                or (row["project_id"], row["owner_conversation_id"]) != (project_id, owner_conversation_id)
            ):
                return False
            total = await connection.scalar(
                select(
                    func.coalesce(
                        func.sum(
                            chat_attachments.c.size_bytes
                            + chat_attachments.c.derived_size_bytes
                        ),
                        0,
                    )
                ).where(
                    and_(
                        _scope_condition(project_id, owner_conversation_id),
                        chat_attachments.c.storage_purged_at.is_(None),
                    )
                )
            )
            current_derived = int(row["derived_size_bytes"])
            if int(total or 0) - current_derived + derived_size_bytes > workspace_max_bytes:
                await connection.execute(
                    update(chat_attachments)
                    .where(chat_attachments.c.id == attachment_id)
                    .values(
                        parse_status="failed",
                        parse_error_code="workspace_attachment_quota_exceeded",
                        parse_worker_id=None,
                        parse_lease_expires_at=None,
                        updated_at=_now(),
                    )
                )
                return False
            publish_derived()
            await connection.execute(
                update(chat_attachments)
                .where(chat_attachments.c.id == attachment_id)
                .values(
                    parse_status="processed",
                    parse_error_code=None,
                    parse_worker_id=None,
                    parse_lease_expires_at=None,
                    derived_size_bytes=derived_size_bytes,
                    updated_at=_now(),
                )
            )
        return True

    async def fail_attachment_parse(
        self,
        attachment_id: UUID,
        worker_id: str,
        error_code: str,
    ) -> None:
        async with business_write(self) as connection:
            await connection.execute(
                update(chat_attachments)
                .where(
                    and_(
                        chat_attachments.c.id == attachment_id,
                        chat_attachments.c.parse_lease_expires_at > func.clock_timestamp(),
                        chat_attachments.c.parse_worker_id == worker_id,
                        chat_attachments.c.status.in_(["staged", "attached"]),
                        chat_attachments.c.parse_status == "processing",
                    )
                )
                .values(
                    parse_status="failed",
                    parse_error_code=error_code[:80],
                    parse_worker_id=None,
                    parse_lease_expires_at=None,
                    updated_at=_now(),
                )
            )

    async def renew_attachment_parse_lease(
        self,
        attachment_id: UUID,
        worker_id: str,
        *,
        lease_seconds: int,
    ) -> bool:
        """在长解析期间续租；失去 claim 的 worker 不再延长旧租约。"""

        async with business_write(self) as connection:
            result = await connection.execute(
                update(chat_attachments)
                .where(
                    and_(
                        chat_attachments.c.id == attachment_id,
                        chat_attachments.c.status.in_(["staged", "attached"]),
                        chat_attachments.c.parse_status == "processing",
                        chat_attachments.c.parse_lease_expires_at > func.clock_timestamp(),
                        chat_attachments.c.parse_worker_id == worker_id,
                    )
                )
                .values(
                    parse_lease_expires_at=_now() + timedelta(seconds=lease_seconds),
                    updated_at=_now(),
                )
            )
        return result.rowcount == 1

    async def create_message_pair(
        self,
        conversation_id: UUID,
        user_id: str,
        project_id: UUID | None,
        request_id: str,
        content: str,
        *,
        attachment_ids: Sequence[UUID],
        model_id: str,
        model_provider: str,
        model_name: str,
        model_display_name: str,
        model_supports_image: bool,
        max_attachment_count: int,
        max_total_bytes: int,
        user_display_metadata: dict[str, Any] | None = None,
        task_context: dict[str, Any] | None = None,
        resource_drafts: tuple | None = None,
    ) -> PreparedMessagePair:
        if len(attachment_ids) > max_attachment_count:
            raise AttachmentStateError("单条消息附件数量超过限制。", "attachment_count_exceeded")
        if len(set(attachment_ids)) != len(attachment_ids):
            raise AttachmentStateError("附件 ID 不能重复。", "duplicate_attachment_id")
        timestamp = _now()
        user_message_id = uuid4()
        assistant_message_id = uuid4()
        sorted_ids = sorted(attachment_ids, key=str)
        async with business_write(self) as connection:
            if project_id is not None:
                await lock_active_project(connection, project_id, user_id)
            if task_context:
                from melonclaw.repository.tasks import task_lock
                await task_lock(connection)
            conversation = (
                await connection.execute(
                    select(chat_conversations)
                    .where(
                        and_(
                            chat_conversations.c.id == conversation_id,
                            chat_conversations.c.user_id == user_id,
                            (
                                chat_conversations.c.project_id == project_id
                                if project_id is not None
                                else chat_conversations.c.project_id.is_(None)
                            ),
                        )
                    )
                    .with_for_update()
                )
            ).mappings().first()
            if conversation is None:
                raise ConversationNotFoundError
            rows = []
            if sorted_ids:
                rows = (
                    await connection.execute(
                        select(chat_attachments)
                        .where(chat_attachments.c.id.in_(sorted_ids))
                        .order_by(chat_attachments.c.id)
                        .with_for_update()
                    )
                ).mappings().all()
            if len(rows) != len(sorted_ids):
                raise AttachmentNotFoundError()
            by_id = {UUID(str(row["id"])): row for row in rows}
            max_seq = await connection.scalar(
                select(func.coalesce(func.max(chat_messages.c.seq), 0)).where(
                    chat_messages.c.conversation_id == conversation_id
                )
            )
            first_seq = int(max_seq or 0) + 1
            total_bytes = 0
            ocr_image_ids: list[str] = []
            for attachment_id in attachment_ids:
                row = by_id.get(attachment_id)
                valid_scope = (
                    row is not None
                    and row["user_id"] == user_id
                    and (
                        (
                            project_id is not None
                            and row["project_id"] == project_id
                            and row["owner_conversation_id"] is None
                        )
                        or (
                            project_id is None
                            and row["project_id"] is None
                            and row["owner_conversation_id"] == conversation_id
                        )
                    )
                )
                if not valid_scope:
                    raise AttachmentNotFoundError()
                if row["status"] not in {"staged", "attached"}:
                    raise AttachmentNotFoundError()
                if row["kind"] == "archive":
                    if row["parse_status"] != "not_required":
                        raise AttachmentStateError("ZIP 附件状态无效。", "attachment_parse_failed")
                elif row["kind"] != "image" or not model_supports_image:
                    _require_parsed_attachment(row)
                    if row["kind"] == "image":
                        ocr_image_ids.append(str(attachment_id))
                total_bytes += int(row["size_bytes"])
            if total_bytes > max_total_bytes:
                raise AttachmentStateError("单条消息附件总大小超过限制。", "message_attachment_too_large")
            title_source = content.strip() or (
                str(by_id[attachment_ids[0]]["original_name"]) if attachment_ids else "附件消息"
            )
            title = _conversation_title(title_source) or "附件消息"
            user_metadata = {**(user_display_metadata or {})}
            if ocr_image_ids:
                user_metadata["ocr_attachment_ids"] = ocr_image_ids
            inserted = await connection.execute(
                insert(chat_messages).returning(chat_messages),
                [
                    {
                        "id": user_message_id,
                        "conversation_id": conversation_id,
                        "seq": first_seq,
                        "request_id": request_id,
                        "role": "user",
                        "content": content,
                        "status": "completed",
                        "display_metadata": user_metadata,
                        "error_code": None,
                        "model_id": None,
                        "model_provider": None,
                        "model_name": None,
                        "model_display_name": None,
                        "created_at": timestamp,
                        "updated_at": timestamp,
                    },
                    {
                        "id": assistant_message_id,
                        "conversation_id": conversation_id,
                        "seq": first_seq + 1,
                        "request_id": request_id,
                        "role": "assistant",
                        "content": "",
                        "status": "pending",
                        "execution_snapshot": {},
                        "ui_specs": [],
                        "execution_duration_ms": None,
                        "display_metadata": {},
                        "error_code": None,
                        "model_id": model_id,
                        "model_provider": model_provider,
                        "model_name": model_name,
                        "model_display_name": model_display_name,
                        "created_at": timestamp,
                        "updated_at": timestamp,
                    },
                ],
            )
            message_rows = {
                UUID(str(row["id"])): row for row in inserted.mappings().all()
            }
            if resource_drafts:
                from melonclaw.repository.resource_binding import binding_for, verify_binding
                context, environment, mcp = resource_drafts
                if context.user_id != user_id:
                    raise ValueError("资源用户不匹配。")
                binding = binding_for(context, conversation_id, project_id, request_id, user_message_id)
                scope = "global" if context.tenant_role in {"admin", "owner"} else "user"
                await verify_binding(connection, binding, scope)
                if environment:
                    await self._stage_environment(connection, binding, *environment)
                if mcp:
                    await self._stage_mcp_drafts(connection, binding, mcp)
            if task_context:
                from melonclaw.repository.task_chat import bind_context
                await bind_context(connection, user_id, task_context)
            if len(message_rows) != 2:
                raise AttachmentError("消息创建失败。", "message_storage_error", 503)
            if attachment_ids:
                await connection.execute(
                    insert(chat_message_attachments),
                    [
                        {
                            "message_id": user_message_id,
                            "attachment_id": attachment_id,
                            "ordinal": ordinal,
                            "created_at": timestamp,
                        }
                        for ordinal, attachment_id in enumerate(attachment_ids)
                    ],
                )
                await connection.execute(
                    update(chat_attachments)
                    .where(
                        and_(
                            chat_attachments.c.id.in_(list(attachment_ids)),
                            chat_attachments.c.status == "staged",
                        )
                    )
                    .values(status="attached", expires_at=None, updated_at=timestamp)
                )
            await connection.execute(
                update(chat_conversations)
                .where(chat_conversations.c.id == conversation_id)
                .values(title=title if conversation["title"] == "新会话" else conversation["title"], updated_at=timestamp)
            )
        summaries = tuple(
            _summary(_attachment_dict(by_id[attachment_id]))
            for attachment_id in attachment_ids
        )
        return PreparedMessagePair(
            request_id,
            _message_dict(message_rows[user_message_id]),
            _message_dict(message_rows[assistant_message_id]),
            summaries,
        )

    async def _lock_attachment_scope(
        self,
        connection: Any,
        project_id: UUID | None,
        conversation_id: UUID | None,
    ) -> None:
        scope = (
            f"project:{project_id}"
            if project_id is not None
            else f"conversation:{conversation_id}"
        )
        await connection.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
            {"lock_key": f"melonclaw:attachments:{scope}"},
        )
