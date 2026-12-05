import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from app.core import middleware
from app.main import app
from app.services import planning_service


PLAN_PAYLOAD = {
    "origin": {"latitude": 43.65, "longitude": -79.38},
    "destination": {"latitude": 43.70, "longitude": -79.42},
    "constraints": {},
}


@pytest.fixture
def events(monkeypatch):
    logger = Mock()
    monkeypatch.setattr(middleware, "logger", logger)
    return logger


@pytest.fixture
def offline_plan(monkeypatch):
    # Exercise the endpoint and middleware without Google.
    monkeypatch.setattr(
        planning_service,
        "explore_plan",
        AsyncMock(
            return_value=planning_service.PlanningSearchResult(
                departure_time=datetime.now(timezone.utc),
                journeys=[],
                errors=[],
            )
        ),
    )


def test_plan_matches_header_to_existing_body_id(events, offline_plan):
    client = TestClient(app)
    response = client.post("/plan", json=PLAN_PAYLOAD, headers={"X-Request-ID": "client-id"})
    request_id = response.headers["X-Request-ID"]

    assert response.status_code == 200
    assert UUID(request_id).version == 4
    assert response.json()["requestId"] == request_id
    assert client.get("/health").headers.get("X-Request-ID") is None
    events.info.assert_any_call("planning_request_started", request_id=request_id)
    assert events.info.call_args.args == ("planning_request_completed",)
    assert events.info.call_args.kwargs["request_id"] == request_id
    assert events.info.call_args.kwargs["http_status"] == 200


def test_plan_under_root_path_is_correlated(events, offline_plan):
    response = TestClient(app, root_path="/api").post("/api/plan", json=PLAN_PAYLOAD)

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == response.json()["requestId"]


def test_validation_error_is_correlated_without_logging_input(events):
    response = TestClient(app).post("/plan", json={"origin": "private address"})
    request_id = response.headers["X-Request-ID"]

    assert response.status_code == 422
    assert UUID(request_id).version == 4
    assert "detail" in response.json()
    assert events.info.call_args.args == ("planning_request_failed",)
    assert events.info.call_args.kwargs["http_status"] == 422
    assert events.info.call_args.kwargs["request_id"] == request_id
    assert "private address" not in str(events.mock_calls)


@pytest.fixture
def error_app():
    test_app = FastAPI()
    test_app.add_middleware(middleware.PlanningRequestMiddleware)
    test_app.add_exception_handler(Exception, middleware.internal_server_error)
    return test_app


def test_handled_http_error_preserves_status_body_and_headers(error_app, events):
    @error_app.post("/plan")
    async def fail():
        raise HTTPException(
            503, detail="upstream unavailable", headers={"Retry-After": "30"}
        )

    response = TestClient(error_app).post("/plan")
    assert response.status_code == 503
    assert response.json() == {"detail": "upstream unavailable"}
    assert response.headers["Retry-After"] == "30"
    assert UUID(response.headers["X-Request-ID"]).version == 4
    assert events.warning.call_args.kwargs["http_status"] == 503


def test_unhandled_error_is_correlated_and_still_propagates(error_app, events):
    failure = RuntimeError("sensitive upstream details")

    @error_app.post("/plan")
    async def fail():
        raise failure

    response = TestClient(error_app, raise_server_exceptions=False).post("/plan")
    request_id = response.headers["X-Request-ID"]
    assert response.status_code == 500
    assert response.text == "Internal Server Error"
    assert UUID(request_id).version == 4
    assert events.error.call_args.args == ("planning_request_failed",)
    assert events.error.call_args.kwargs["request_id"] == request_id
    assert "sensitive upstream details" not in str(events.mock_calls)

    with pytest.raises(RuntimeError) as raised:
        TestClient(error_app).post("/plan")
    assert raised.value is failure


def test_concurrent_requests_have_independent_state(error_app, events):
    async def run():
        first_entered = asyncio.Event()
        second_entered = asyncio.Event()

        @error_app.post("/plan")
        async def plan(request: Request):
            tracker = request.state.metrics
            if request.headers["X-Test-Request"] == "first":
                tracker.increment("first_only")
                first_entered.set()
                await second_entered.wait()
            else:
                await first_entered.wait()
                tracker.increment("second_only")
                second_entered.set()
            return {
                "request_id": request.state.request_id,
                "counters": tracker.snapshot()["counters"],
            }

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=error_app), base_url="http://test"
        ) as client:
            return await asyncio.wait_for(
                asyncio.gather(
                    client.post("/plan", headers={"X-Test-Request": "first"}),
                    client.post("/plan", headers={"X-Test-Request": "second"}),
                ),
                timeout=5,
            )

    first, second = asyncio.run(run())
    first_id, second_id = first.headers["X-Request-ID"], second.headers["X-Request-ID"]
    assert first_id != second_id
    assert first.json() == {"request_id": first_id, "counters": {"first_only": 1}}
    assert second.json() == {"request_id": second_id, "counters": {"second_only": 1}}
