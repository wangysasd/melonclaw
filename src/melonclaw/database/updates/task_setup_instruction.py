"""历史任务设置气泡只保留原始任务要求。"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

# 匹配历史生成的标题、四种计划文案及正文前的空行。
_HEADER = (
    r"^(创建任务|修改任务)：.*?\n执行计划："
    r"(手动执行|指定时间一次：[0-9-]+ [0-9:]+（北京时间）"
    r"|每天 [0-9:]+（北京时间）|每周 [0-9:]+（北京时间），星期[一二三四五六日])\n\n"
)


async def upgrade(connection: AsyncConnection) -> None:
    await connection.execute(
        text("""
            UPDATE chat_messages
            SET content = regexp_replace(content, :header, '')
            WHERE role = 'user'
              AND jsonb_typeof(display_metadata -> 'task_setup') = 'object'
              AND content ~ :header
            """),
        {"header": _HEADER},
    )
