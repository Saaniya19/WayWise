from time import perf_counter_ns
from uuid import uuid4

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logger import get_logger
from app.core.metrics import RequestMetrics


logger = get_logger(__name__)
REQUEST_ID_HEADER = "X-Request-ID"


class PlanningRequestMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        root_path = scope.get("root_path", "").rstrip("/")
        if scope["path"] not in ("/plan", f"{root_path}/plan"):
            await self.app(scope, receive, send)
            return

        started = perf_counter_ns()
        request_id = str(uuid4())
        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        state["metrics"] = RequestMetrics()
        logger.info("planning_request_started", request_id=request_id)

        http_status = 500

        async def send_with_request_id(message: Message) -> None:
            nonlocal http_status
            if message["type"] == "http.response.start":
                http_status = message["status"]
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:
            logger.error(
                "planning_request_failed",
                request_id=request_id,
                http_status=http_status,
                duration_ms=(perf_counter_ns() - started) / 1_000_000,
            )
            raise
        else:
            log = logger.warning if http_status >= 500 else logger.info
            event = (
                "planning_request_failed" if http_status >= 400 else "planning_request_completed"
            )
            log(
                event,
                request_id=request_id,
                http_status=http_status,
                duration_ms=(perf_counter_ns() - started) / 1_000_000,
            )


async def internal_server_error(request: Request, exc: Exception) -> PlainTextResponse:
    # Starlette renders unhandled errors outside user middleware and re-raises.
    # Preserve its default 500 body while attaching the ID when available.
    request_id = getattr(request.state, "request_id", None)
    headers = {REQUEST_ID_HEADER: request_id} if request_id else None
    return PlainTextResponse("Internal Server Error", status_code=500, headers=headers)
