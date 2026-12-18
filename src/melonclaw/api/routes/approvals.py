"""HITL 审批恢复路由。"""

from __future__ import annotations

from time import perf_counter
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from melonclaw.api.dependencies import get_chat_service
from melonclaw.api.errors import error_response
from melonclaw.api.schemas import ApprovalRequest
from melonclaw.api.sse import stream_response
from melonclaw.services.execution_finalize import close_prepared

router = APIRouter()


@router.post(
    "/api/conversations/{conversation_id}/approval",
    response_model=None,
    response_class=StreamingResponse,
)
async def submit_approval(
    request: Request,
    conversation_id: UUID,
    payload: ApprovalRequest,
) -> JSONResponse | StreamingResponse:
    manager = get_chat_service(request)
    if not manager.ready:
        return JSONResponse(await manager.status(), status_code=503)
    try:
        preparation_started = getattr(request.state, "preparation_started_at", perf_counter())
        execution, command = await manager.prepare_approval(
            conversation_id,
            payload.user_id,
            payload.decisions,
            approval_batch_id=payload.approval_batch_id,
            assistant_message_id=payload.assistant_message_id,
            user_context=request.state.user,
        )
        execution.preparation_duration_ms = int((perf_counter() - preparation_started) * 1000)
    except Exception as exc:  # noqa: BLE001 - 准备阶段需要真实 HTTP 状态码
        return error_response(exc)
    return stream_response(manager.stream_execution(execution, agent_input=command), on_close=lambda: close_prepared(manager.storage, execution))
