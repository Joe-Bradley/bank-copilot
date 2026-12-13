import logging
from contextvars import ContextVar
from uuid import uuid4

from fastapi import Request, Response
from fastapi.responses import PlainTextResponse
from starlette.middleware.base import RequestResponseEndpoint


request_id = ContextVar[str]("request_id", default="-")
logger = logging.getLogger("uvicorn.error.bank_copilot")


async def trace_request(request: Request, call_next: RequestResponseEndpoint) -> Response:
    correlation_id = uuid4().hex
    request.state.request_id = correlation_id
    token = request_id.set(correlation_id)
    try:
        response = await call_next(request)
        response.headers["X-Request-ID"] = correlation_id
        return response
    except Exception as exc:
        logger.error("request_id=%s request_failed error=%s", correlation_id, type(exc).__name__)
        raise
    finally:
        request_id.reset(token)
        route = getattr(request.scope.get("route"), "path", "-")
        logger.info("request_id=%s method=%s route=%s", correlation_id, request.method, route)


async def internal_server_error(request: Request, _exc: Exception) -> Response:
    correlation_id = getattr(request.state, "request_id", None)
    headers = {"Cache-Control": "no-store"}
    if correlation_id is not None:
        headers["X-Request-ID"] = correlation_id
    return PlainTextResponse("Internal Server Error", status_code=500, headers=headers)
