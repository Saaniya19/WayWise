import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import httpx
from fastapi.testclient import TestClient

from app.api import planning
from app.main import app
from app.models.candidates import TransitStation
from app.models.common import Location
from app.models.planning import PlanningResponse
from app.services import transfer_candidates
from app.services.route_request_cache import RouteRequestCache


ORIGIN = {"latitude": 43.47, "longitude": -80.54}
DESTINATION = {"latitude": 43.46, "longitude": -80.48}
PAYLOAD = {"origin": ORIGIN, "destination": DESTINATION, "constraints": {}}


def test_walking_preview_needs_no_google_client(monkeypatch):
    def unexpected_routing(**kwargs):
        raise AssertionError("Walking-only eligibility needs no external routing in the preview")

    monkeypatch.setattr(RouteRequestCache, "for_planning", unexpected_routing)
    response = TestClient(app).post("/plan?preview=scenarios", json=PAYLOAD)

    assert response.status_code == 200
    result = response.json()
    assert result["requestId"] == response.headers["X-Request-ID"]
    assert result["baselineModes"] == ["WALK"]
    assert result["scenarios"] == []
    assert result["googleRequests"] == 0


def test_preview_routes_candidates_and_builds_scenarios(monkeypatch):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "test-key")
    station = TransitStation(
        id="station-a", name="Station A", location=Location(latitude=43.47, longitude=-80.51)
    )
    monkeypatch.setattr(transfer_candidates, "load_stations", lambda: (station,))
    calls = []

    def respond(request):
        body = json.loads(request.content)
        assert body["travelMode"] == "DRIVE"
        if request.url.path.endswith("computeRoutes"):
            calls.append("direct")
            return httpx.Response(200, json={"routes": [{"duration": "600s", "legs": []}]})
        assert request.url.path.endswith("computeRouteMatrix")
        origins = body["origins"]
        origin = origins[0]["waypoint"]["location"]["latLng"]
        calls.append("access" if origin["latitude"] == ORIGIN["latitude"]
                     and origin["longitude"] == ORIGIN["longitude"] else "egress")
        return httpx.Response(200, json=[
            {"condition": "ROUTE_EXISTS", "duration": "120s", "distanceMeters": 1000}
        ])

    cache_factory = RouteRequestCache.for_planning
    monkeypatch.setattr(
        RouteRequestCache, "for_planning",
        lambda **kwargs: cache_factory(**kwargs, transport=httpx.MockTransport(respond)),
    )
    departure = datetime.now(timezone(timedelta(hours=-5))) + timedelta(days=1)
    response = TestClient(app).post("/plan?preview=scenarios", json={
        **PAYLOAD,
        "departureTime": departure.isoformat(),
        "constraints": {
            "driving": {
                "limitType": "TIME", "maxInitialSeconds": "NO_LIMIT", "maxFinalSeconds": 600,
            },
            "transit": {"maxTransfers": 0},
        },
    })

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["requestId"] == response.headers["X-Request-ID"]
    assert datetime.fromisoformat(result["departureTime"]) == departure
    assert result["baselineModes"] == ["WALK", "DRIVE", "TRANSIT"]
    assert result["initialCandidates"][0]["end"] == "ACCESS"
    assert result["finalCandidates"][0]["end"] == "EGRESS"
    assert [
        (row["initial_candidate"] is not None, row["final_candidate"] is not None)
        for row in result["scenarios"]
    ] == [(False, True), (True, False), (True, True)]
    assert sorted(calls) == ["access", "direct", "egress"]
    assert result["googleRequests"] == 3
    assert result["warnings"] == []


def test_preview_reports_pending_bike_screening():
    response = TestClient(app).post("/plan?preview=scenarios", json={
        **PAYLOAD,
        "constraints": {
            "biking": {"limitType": "DISTANCE", "maxFinalKm": 3},
            "transit": {"maxTransfers": 0},
        },
    })

    assert response.status_code == 200
    result = response.json()
    assert result["finalModes"] == ["WALK", "BICYCLE"]
    assert result["scenarios"] == []
    assert result["googleRequests"] == 0
    assert "Bicycle transfer" in result["warnings"][0]


def test_plan_without_preview_keeps_journey_response(monkeypatch):
    async def legacy_plan(request, *, request_id):
        return PlanningResponse(
            requestId=request_id, departureTime=datetime.now(timezone.utc), isPartial=True,
        )

    service = AsyncMock(side_effect=legacy_plan)
    monkeypatch.setattr(planning, "planJourneyService", service)
    response = TestClient(app).post("/plan", json=PAYLOAD)

    service.assert_awaited_once()
    assert response.status_code == 200
    result = response.json()
    assert result["requestId"] == response.headers["X-Request-ID"]
    assert result["journeys"] == []
    assert result["isPartial"] is True


def test_preview_timeout_returns_correlated_gateway_timeout(monkeypatch):
    monkeypatch.setattr(planning, "preview_planning", AsyncMock(side_effect=TimeoutError))
    response = TestClient(app).post("/plan?preview=scenarios", json=PAYLOAD)

    assert response.status_code == 504
    assert response.headers["X-Request-ID"]
    assert response.json() == {"detail": "Planning preview timed out"}
