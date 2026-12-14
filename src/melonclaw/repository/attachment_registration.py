"""仅撤销本次上传尚未发出 OCR 的登记。"""

from uuid import UUID

from sqlalchemy import delete, select

from melonclaw.database.schema import chat_attachments, chat_message_attachments
from melonclaw.repository.accounts import business_write


async def withdraw_upload(storage, attachment_id: UUID, user_id: str, worker: str | None) -> bool:
    """创建提交结果不确定时也按新 UUID 检查，不能碰已绑定或被接管的记录。"""
    async with business_write(storage) as conn:
        row = (await conn.execute(
            select(chat_attachments).where(chat_attachments.c.id == attachment_id).with_for_update()
        )).mappings().first()
        if row is None:
            return True
        if row["user_id"] != user_id or row["status"] != "staged":
            return False
        if row["parse_status"] == "processing":
            if not worker or row["parse_worker_id"] != worker:
                return False
        elif row["parse_status"] not in ("pending", "not_required"):
            return False
        bound = await conn.scalar(select(chat_message_attachments.c.attachment_id).where(
            chat_message_attachments.c.attachment_id == attachment_id,
        ))
        if bound:
            return False
        await conn.execute(delete(chat_attachments).where(chat_attachments.c.id == attachment_id))
        return True
