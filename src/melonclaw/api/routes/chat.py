"""聊天消息流路由。"""

from __future__ import annotations

from time import perf_counter
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from melonclaw.api.dependencies import get_chat_service
from melonclaw.api.errors import error_response
from melonclaw.api.schemas import MessageRequest
from melonclaw.api.sse import stream_response
from melonclaw.services.execution_finalize import close_prepared

router = APIRouter()


@router.post(
    "/api/conversations/{conversation_id}/messages",
    response_model=None,
    response_class=StreamingResponse,
)
async def send_message(
    request: Request,
    conversation_id: UUID,
    payload: MessageRequest,
) -> JSONResponse | StreamingResponse:
    manager = get_chat_service(request)
    if not manager.ready:
        return JSONResponse(await manager.status(), status_code=503)
    try:
        preparation_started = getattr(request.state, "preparation_started_at", perf_counter())
        execution = await manager.prepare_message(
            conversation_id,
            payload.user_id,
            str(payload.request_id),
            payload.content,
            model_id=payload.model_id,
            skill_id=payload.skill_id,
            attachment_ids=payload.attachment_ids,
            capabilities=payload.capabilities,
            knowledge_base_ids=payload.knowledge_base_ids,
            user_context=request.state.user,
            **({"ui_action": payload.ui_action} if payload.ui_action else {}),
        )
        execution.preparation_duration_ms = int((perf_counter() - preparation_started) * 1000)
    except Exception as exc:  # noqa: BLE001 - 准备阶段需要真实 HTTP 状态码
        return error_response(exc)
    return stream_response(manager.stream_execution(execution), on_close=lambda: close_prepared(manager.storage, execution))
