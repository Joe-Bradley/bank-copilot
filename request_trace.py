import logging
from contextvars import ContextVar
from time import perf_counter
from uuid import uuid4

from fastapi import Request, Response
from fastapi.responses import PlainTextResponse
from starlette.datastructures import MutableHeaders
from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send


request_id = ContextVar[str]("request_id", default="-")
logger = logging.getLogger("uvicorn.error.bank_copilot")


def mark_first_answer(request: Request) -> None:
    if getattr(request.state, "first_answer_at", None) is None:
        request.state.first_answer_at = perf_counter()


class RequestTraceMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = perf_counter()
        correlation_id = uuid4().hex
        state = scope.setdefault("state", {})
        state["request_id"] = correlation_id
        token = request_id.set(correlation_id)
        status = None
        body_complete = False
        failed = False

        async def traced_send(message: Message) -> None:
            nonlocal status, body_complete
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Request-ID"] = correlation_id
                status = message["status"]
            await send(message)
            if message["type"] == "http.response.pathsend" or (
                message["type"] == "http.response.body" and not message.get("more_body", False)
            ):
                body_complete = True

        try:
            await self.app(scope, receive, traced_send)
        except ClientDisconnect:
            raise
        except Exception as exc:
            failed = True
            logger.error("request_id=%s request_failed error=%s", correlation_id, type(exc).__name__)
            raise
        finally:
            if failed and status is None:
                status = 500
            if failed or (status is not None and status >= 400):
                outcome = "error"
            elif not body_complete:
                outcome = "interrupted"
            else:
                outcome = state.get("stream_outcome", "success")
            duration_ms = (perf_counter() - started) * 1000
            first_answer_at = state.get("first_answer_at")
            first_answer_ms = "-"
            if first_answer_at is not None:
                first_answer_ms = f"{(first_answer_at - started) * 1000:.1f}"
            route = getattr(scope.get("route"), "path", "-")
            request_id.reset(token)
            logger.info(
                "request_id=%s method=%s route=%s status=%s outcome=%s duration_ms=%.1f first_answer_ms=%s",
                correlation_id, scope["method"], route, status if status is not None else "-",
                outcome, duration_ms, first_answer_ms,
            )


async def internal_server_error(request: Request, _exc: Exception) -> Response:
    correlation_id = getattr(request.state, "request_id", None)
    headers = {"Cache-Control": "no-store"}
    if correlation_id is not None:
        headers["X-Request-ID"] = correlation_id
    return PlainTextResponse("Internal Server Error", status_code=500, headers=headers)
