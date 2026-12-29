import json
from datetime import datetime, timedelta, timezone
from os import access
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api import planning
from app.main import app
from app.models.candidates import TransitStation
from app.models.common import Location
from app.models.planning import PlanningResponse
from app.services import transfer_candidates
from app.services.route_request_cache import RouteRequestCache
from app.services.google_routes_client import GoogleRoutesAuthenticationError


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
    assert result["journeyPreview"] is None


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
                "limitType": "TIME", "initialLimit": "NO_LIMIT", "finalLimit": 600,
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
            "biking": {"limitType": "DISTANCE", "finalLimit": 3},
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
    async def ranked_plan(request, *, request_id, metrics):
        return PlanningResponse(
            requestId=request_id,
            departureTime=datetime.now(timezone.utc),
            isPartial=False,
        )

    service = AsyncMock(side_effect=ranked_plan)
    monkeypatch.setattr(planning, "plan_ranked_journeys", service)

    response = TestClient(app).post("/plan", json=PAYLOAD)

    service.assert_awaited_once()
    assert response.status_code == 200

    result = response.json()
    assert result["requestId"] == response.headers["X-Request-ID"]
    assert result["journeys"] == []
    assert result["isPartial"] is False


def test_preview_timeout_returns_correlated_gateway_timeout(monkeypatch):
    monkeypatch.setattr(planning, "preview_planning", AsyncMock(side_effect=TimeoutError))
    response = TestClient(app).post("/plan?preview=scenarios", json=PAYLOAD)

    assert response.status_code == 504
    assert response.headers["X-Request-ID"]
    assert response.json() == {"detail": "Planning preview timed out"}



@pytest.mark.parametrize(
    "scenario_transit",
    ["success", "no_routes", "missed_connection", "no_access", "no_connector", "zero_connector"],
)
def test_journey_preview_reports_each_leg_outcome(monkeypatch, scenario_transit):
    if scenario_transit == "zero_connector":
        # Preserve the captured Kitchener GO case under its original tolerance.
        monkeypatch.setattr("app.services.journey_composer.SEGMENT_CONTINUITY_TOLERANCE_METERS", 15)
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "test-key")
    station_point = {"latitude": 43.455686, "longitude": -80.49313}
    parking_endpoint = {"latitude": 43.4555622, "longitude": -80.4930501}
    connector_snap = {"latitude": 43.4555554, "longitude": -80.4930702}
    station = TransitStation(id="station-a", name="Station A", location=Location(**station_point))
    monkeypatch.setattr(transfer_candidates, "load_stations", lambda: (station,))
    route_calls = []

    def respond(request):
        body = json.loads(request.content)
        if request.url.path.endswith("computeRouteMatrix"):
            return httpx.Response(200, json=[
                {"condition": "ROUTE_EXISTS", "duration": "120s", "distanceMeters": 1000}
            ])

        mode = body["travelMode"]
        start = body["origin"]["location"]["latLng"]
        end = body["destination"]["location"]["latLng"]
        route_calls.append((mode, start, end))
        seconds = 600
        step = {"travelMode": mode}
        if mode == "DRIVE" and end == station_point and scenario_transit == "no_access":
            return httpx.Response(200, json={"routes": []})
        if scenario_transit == "no_connector":
            if mode == "DRIVE" and end == station_point:
                end = {**end, "latitude": end["latitude"] + 0.0003}
            elif mode == "WALK" and end == station_point:
                return httpx.Response(200, json={"routes": []})
        if scenario_transit == "zero_connector":
            if mode == "DRIVE" and end == station_point:
                end = parking_endpoint
            elif mode == "WALK" and end == station_point:
                return httpx.Response(200, json={"routes": [{
                    "duration": "0s",
                    "legs": [{
                        "startLocation": {"latLng": connector_snap},
                        "endLocation": {"latLng": connector_snap},
                        "steps": [{"travelMode": "WALK", "staticDuration": "0s"}],
                    }],
                }]})
        if mode == "TRANSIT":
            departure = datetime.fromisoformat(body["departureTime"])
            if start == station_point:
                if scenario_transit == "no_routes":
                    return httpx.Response(200, json={"routes": []})
                if scenario_transit == "missed_connection":
                    departure -= timedelta(minutes=1)
            step["transitDetails"] = {"stopDetails": {
                "departureStop": {"location": {"latLng": start}},
                "arrivalStop": {"location": {"latLng": end}},
                "departureTime": departure.isoformat(),
                "arrivalTime": (departure + timedelta(seconds=seconds)).isoformat(),
            }}
        return httpx.Response(200, json={"routes": [{
            "duration": f"{seconds}s",
            "distanceMeters": 1000,
            "legs": [{
                "startLocation": {"latLng": start},
                "endLocation": {"latLng": end},
                "steps": [step],
            }],
        }]})

    cache_factory = RouteRequestCache.for_planning
    monkeypatch.setattr(
        RouteRequestCache, "for_planning",
        lambda **kwargs: cache_factory(**kwargs, transport=httpx.MockTransport(respond)),
    )
    departure = (datetime.now(timezone.utc) + timedelta(days=1)).replace(microsecond=500)
    response = TestClient(app).post("/plan?preview=journeys&scenario=1", json={
        **PAYLOAD,
        "departureTime": departure.isoformat(),
        "constraints": {
            "driving": {"limitType": "TIME", "initialLimit": "NO_LIMIT"},
            "transit": {"maxTransfers": 0},
        },
    })

    assert response.status_code == 200, response.text
    result = response.json()
    preview = result["journeyPreview"]
    assert result["requestId"] == response.headers["X-Request-ID"]
    assert datetime.fromisoformat(result["departureTime"]) == departure.replace(microsecond=0)
    assert {mode: len(journeys) for mode, journeys in preview["baselines"].items()} == {
        "WALK": 1, "DRIVE": 1, "TRANSIT": 1,
    }
    assert preview["scenarioNumber"] == 1
    diagnostics = preview["scenarioDiagnostics"]
    assert diagnostics["assemblyRejections"] == []
    access, *remaining = diagnostics["lookups"]
    assert access["leg"] == "access"
    assert access["normalizedAlternatives"] == (0 if scenario_transit == "no_access" else 1)
    assert access["acceptedAlternatives"] == (
        0 if scenario_transit in ("no_access", "no_connector") else 1
    )
    assert route_calls.count(("DRIVE", ORIGIN, DESTINATION)) == 1

    if scenario_transit == "no_access":
        assert remaining == []
        assert preview["scenarioJourneys"] == []
        return

    if scenario_transit == "no_connector":
        [connector] = remaining
        assert connector["leg"] == "connector"
        assert connector["normalizedAlternatives"] == 0
        assert "Required walking connector could not be constructed." in access["rejectionReasons"][0]        
        assert preview["scenarioJourneys"] == []
        return

    if scenario_transit == "zero_connector":
        connector, transit = remaining
        assert connector["leg"] == "connector"
        assert connector["acceptedAlternatives"] == 1
        assert ("TRANSIT", parking_endpoint, DESTINATION) in route_calls
        assert ("TRANSIT", station_point, DESTINATION) not in route_calls
    else:
        assert ("TRANSIT", station_point, DESTINATION) in route_calls
        [transit] = remaining
    assert transit["leg"] == "transit"
    assert transit["outcome"] == "complete"
    assert transit["normalizedAlternatives"] == (0 if scenario_transit == "no_routes" else 1)
    assert result["googleRequests"] == (7 if scenario_transit == "zero_connector" else 6)

    if scenario_transit in ("success", "zero_connector"):
        [journey] = preview["scenarioJourneys"]
        assert [segment["kind"] for segment in journey["segments"]] == ["DRIVE", "PARK", "TRANSIT"]
        assert all(
            first["endTime"] == second["startTime"]
            for first, second in zip(journey["segments"], journey["segments"][1:])
        )
        assert transit["acceptedAlternatives"] == 1
    else:
        assert preview["scenarioJourneys"] == []
        assert transit["acceptedAlternatives"] == 0
        if scenario_transit == "missed_connection":
            assert transit["evaluatedAlternatives"] == 1
            assert "infeasible connection" in transit["rejectionReasons"][0]
        else:
            assert transit["evaluatedAlternatives"] == 0
            assert transit["rejectionReasons"] == []


def test_journey_preview_rejects_a_missing_scenario_number():
    response = TestClient(app).post("/plan?preview=journeys&scenario=1", json=PAYLOAD)

    assert response.status_code == 422
    assert response.json()["detail"] == "Scenario 1 is out of range. Generated 0 scenarios."


def test_journey_preview_returns_without_a_transfer_scenario(monkeypatch):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "test-key")

    def respond(request):
        assert json.loads(request.content)["travelMode"] == "WALK"
        return httpx.Response(200, json={"routes": []})

    cache_factory = RouteRequestCache.for_planning
    monkeypatch.setattr(
        RouteRequestCache, "for_planning",
        lambda **kwargs: cache_factory(**kwargs, transport=httpx.MockTransport(respond)),
    )
    response = TestClient(app).post("/plan?preview=journeys", json=PAYLOAD)

    assert response.status_code == 200
    assert response.json()["journeyPreview"] == {
        "baselines": {"WALK": []}, "scenarioNumber": None, "scenarioJourneys": [],
        "scenarioDiagnostics": None,
    }
    assert response.json()["googleRequests"] == 1



@pytest.mark.parametrize("fail_one_transfer", [False, True])
def test_full_preview_runs_all_scenarios_and_reports_outcomes(monkeypatch, fail_one_transfer):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "test-key")
    stations = [
        TransitStation(id="a", name="Station A", location=Location(latitude=43.47, longitude=-80.53)),
        TransitStation(id="b", name="Station B", location=Location(latitude=43.47, longitude=-80.52)),
    ]
    monkeypatch.setattr(transfer_candidates, "load_stations", lambda: tuple(stations))
    transfer_origins = []

    def respond(request):
        body = json.loads(request.content)
        if request.url.path.endswith("computeRouteMatrix"):
            assert len(body["origins"]) == 1 and len(body["destinations"]) == 2
            return httpx.Response(200, json=[
                {
                    "destinationIndex": index, "condition": "ROUTE_EXISTS",
                    "duration": "120s", "distanceMeters": 1000,
                }
                for index in range(2)
            ])

        mode = body["travelMode"]
        start = body["origin"]["location"]["latLng"]
        end = body["destination"]["location"]["latLng"]
        step = {"travelMode": mode}
        if mode == "TRANSIT":
            if start != ORIGIN:
                transfer_origins.append(start["longitude"])
                if fail_one_transfer and start["longitude"] == stations[1].location.longitude:
                    return httpx.Response(503)
            departure = datetime.fromisoformat(body["departureTime"].replace("Z", "+00:00"))
            step["transitDetails"] = {"stopDetails": {
                "departureStop": {"location": {"latLng": start}},
                "arrivalStop": {"location": {"latLng": end}},
                "departureTime": departure.isoformat(),
                "arrivalTime": (departure + timedelta(seconds=600)).isoformat(),
            }}
        return httpx.Response(200, json={"routes": [{
            "duration": "600s", "distanceMeters": 1000,
            "legs": [{
                "startLocation": {"latLng": start},
                "endLocation": {"latLng": end},
                "steps": [step],
            }],
        }]})

    cache_factory = RouteRequestCache.for_planning
    monkeypatch.setattr(
        RouteRequestCache, "for_planning",
        lambda **kwargs: cache_factory(**kwargs, transport=httpx.MockTransport(respond)),
    )
    response = TestClient(app).post("/plan?preview=full", json={
        **PAYLOAD,
        "constraints": {
            "driving": {"limitType": "TIME", "initialLimit": 600},
            "transit": {"maxTransfers": 0},
        },
    })

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["requestId"] == response.headers["X-Request-ID"]
    assert sorted(transfer_origins) == sorted(station.location.longitude for station in stations)
    assert result["googleRequests"] == 8
    assert result["rawJourneyCount"] == len(result["rawJourneys"]) == (4 if fail_one_transfer else 5)
    assert result["scenarioCounts"] == {
        "generated": 2, "completed": 1 if fail_one_transfer else 2,
        "failed": int(fail_one_transfer), "cancelled": 0, "notStarted": 0,
    }
    assert result["processedJourneyCount"] == result["rawJourneyCount"]
    by_id = {journey["id"]: journey for journey in result["rawJourneys"]}
    assert set(result["processedJourneyIds"]) == set(by_id)
    ranked = [by_id[journey_id] for journey_id in result["processedJourneyIds"]]
    assert [journey["journeyType"] for journey in ranked] == [
        "DRIVE_ONLY", "TRANSIT_ONLY", "WALK_ONLY",
    ] + ["DRIVE_TRANSIT"] * (1 if fail_one_transfer else 2)
    assert result["constraintRejectedCount"] == result["redundantJourneyCount"] == 0
    assert result["isPartial"] is fail_one_transfer
    assert [error["code"] for error in result["errors"]] == (
        ["SCENARIO_ROUTING_FAILED"] if fail_one_transfer else []
    )



@pytest.mark.parametrize("quota_exhausted", [False, True])
def test_final_preview_returns_ranked_public_response(monkeypatch, quota_exhausted):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "test-key")

    def respond(request):
        body = json.loads(request.content)
        if body["travelMode"] == "TRANSIT":
            assert "departureTime" in body
            return httpx.Response(429 if quota_exhausted else 200, json={"routes": []})
        assert body["travelMode"] == "WALK"
        return httpx.Response(200, json={"routes": [
            {
                "duration": f"{duration}s",
                "distanceMeters": 2000,
                "legs": [{
                    "startLocation": body["origin"]["location"],
                    "endLocation": body["destination"]["location"],
                    "steps": [{"travelMode": "WALK"}],
                }],
            }
            for duration in (180, 800, 120)
        ]})

    cache_factory = RouteRequestCache.for_planning
    monkeypatch.setattr(
        RouteRequestCache, "for_planning",
        lambda **kwargs: cache_factory(**kwargs, transport=httpx.MockTransport(respond)),
    )
    departure = (datetime.now(timezone.utc) + timedelta(days=1)).replace(microsecond=0)
    response = TestClient(app).post("/plan?preview=final", json={
        **PAYLOAD,
        "departureTime": departure.isoformat(),
        "constraints": {
            "maxWalkingSegmentMinutes": 10,
            "transit": {"maxTransfers": 2},
        },
    })

    assert response.status_code == 200, response.text
    result = response.json()
    assert set(result) == {"requestId", "departureTime", "journeys", "isPartial", "errors"}
    assert result["requestId"] == response.headers["X-Request-ID"]
    assert datetime.fromisoformat(result["departureTime"]) == departure
    assert len(result["journeys"]) == 1
    assert result["journeys"][0]["totalDurationSeconds"] == 120
    assert result["isPartial"] is quota_exhausted
    assert [error["code"] for error in result["errors"]] == (
        ["UPSTREAM_QUOTA_EXCEEDED"] if quota_exhausted else []
    )

def test_plan_authentication_failure_returns_503(monkeypatch):
    monkeypatch.setattr(
        planning,
        "plan_ranked_journeys",
        AsyncMock(
            side_effect=GoogleRoutesAuthenticationError(
                "Invalid API credentials"
            )
        ),
    )

    response = TestClient(app).post("/plan", json=PAYLOAD)

    assert response.status_code == 503
    assert response.json() == {
        "detail": "Routing service is unavailable"
    }
    assert response.headers["X-Request-ID"]
