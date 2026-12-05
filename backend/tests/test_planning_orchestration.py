import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.core.metrics import RequestMetrics
from app.models.candidates import TransferCandidate, TransitStation
from app.models.common import Location
from app.models.planning import PlanningRequest
from app.models.routing import Route, TravelMode
from app.services import planning_service, transfer_candidates
from app.services.google_routes_client import GoogleRoutesAuthenticationError, GoogleRoutesError
from app.services.journey_composer import compose_direct_journey
from app.services.route_request_cache import RouteRequestCache
from app.services.transfer_candidates import CandidateSearchResult


ORIGIN = Location(latitude=43.47, longitude=-80.54)
DESTINATION = Location(latitude=43.46, longitude=-80.48)
STATION = TransitStation(
    id="a", name="Station A", location=Location(latitude=43.47, longitude=-80.51)
)
DEPARTURE = (datetime.now(timezone.utc) + timedelta(days=1)).replace(microsecond=123000)
DRIVE_LIMITS = {"limitType": "TIME", "maxInitialSeconds": 600, "maxFinalSeconds": 600}


def planning_request(**constraints):
    return PlanningRequest.model_validate({
        "origin": ORIGIN,
        "destination": DESTINATION,
        "departureTime": DEPARTURE,
        "constraints": constraints,
    })


def mock_google(monkeypatch, respond):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "test-key")
    cache_factory = RouteRequestCache.for_planning
    monkeypatch.setattr(
        RouteRequestCache, "for_planning",
        lambda **kwargs: cache_factory(**kwargs, transport=httpx.MockTransport(respond)),
    )


def candidate(station_id, end):
    return TransferCandidate(
        station=STATION.model_copy(update={"id": station_id}),
        end=end,
        accessMode=TravelMode.DRIVE,
        durationSeconds=60,
    )


def walk_journey(departure_time):
    journey = compose_direct_journey(
        origin=ORIGIN, destination=DESTINATION, departure_time=departure_time,
        mode=TravelMode.WALK,
        route=Route(
            start_location=ORIGIN, end_location=DESTINATION,
            duration_seconds=600, distance_meters=1000,
        ),
    )
    assert journey is not None
    return journey


@pytest.mark.parametrize("has_route", [False, True])
def test_walk_only_plan_is_complete_without_transfer_calls(monkeypatch, has_route):
    requests = []

    def respond(request):
        assert request.url.path.endswith("computeRoutes")
        body = json.loads(request.content)
        requests.append(body["travelMode"])
        data = []
        if has_route:
            data.append({
                "duration": "600s", "distanceMeters": 1000,
                "legs": [{
                    "startLocation": body["origin"]["location"],
                    "endLocation": body["destination"]["location"],
                    "steps": [{"travelMode": "WALK"}],
                }],
            })
        return httpx.Response(200, json={"routes": data})

    mock_google(monkeypatch, respond)
    metrics = RequestMetrics()
    result = asyncio.run(planning_service.explore_plan(planning_request(), metrics=metrics))

    assert requests == ["WALK"]
    assert result.departure_time == DEPARTURE.replace(microsecond=0)
    assert len(result.journeys) == int(has_route)
    assert not result.is_partial
    assert result.errors == []
    assert metrics.snapshot()["outcome"] == "complete"


def test_baselines_overlap_candidate_screening_and_all_scenarios_are_interleaved(monkeypatch):
    async def run():
        baseline_started = asyncio.Event()
        candidate_started = asyncio.Event()
        first_scenario_started = asyncio.Event()
        seen = []
        timestamps = []

        async def baseline(*, mode, departure_time, **kwargs):
            timestamps.append(departure_time)
            if mode == TravelMode.WALK:
                baseline_started.set()
                await candidate_started.wait()
                await first_scenario_started.wait()
                return [walk_journey(departure_time)]
            return []

        async def screen(request, *, end, departure_time, route_cache):
            timestamps.append(departure_time)
            await baseline_started.wait()
            candidate_started.set()
            return CandidateSearchResult([candidate(f"{end}-{i}", end) for i in (1, 2)])

        async def explore(request, scenario, *, departure_time, **kwargs):
            timestamps.append(departure_time)
            first_scenario_started.set()
            seen.append(tuple(
                item.station.id if item else None
                for item in (scenario.initial_candidate, scenario.final_candidate)
            ))
            return [walk_journey(departure_time)]

        monkeypatch.setattr(planning_service, "explore_baseline", baseline)
        monkeypatch.setattr(planning_service, "find_driving_candidates_for_request", screen)
        monkeypatch.setattr(planning_service, "explore_transit_scenario", explore)
        metrics = RequestMetrics()
        result = await planning_service.explore_plan(
            planning_request(driving=DRIVE_LIMITS, transit={"maxTransfers": 0}),
            metrics=metrics,
        )

        assert not result.is_partial
        assert len(result.journeys) == 9
        assert seen == [
            (None, "EGRESS-1"), ("ACCESS-1", None), ("ACCESS-1", "EGRESS-1"),
            (None, "EGRESS-2"), ("ACCESS-2", None), ("ACCESS-1", "EGRESS-2"),
            ("ACCESS-2", "EGRESS-1"), ("ACCESS-2", "EGRESS-2"),
        ]
        assert all(timestamp == result.departure_time for timestamp in timestamps)
        assert metrics.snapshot()["counters"]["transfer_searches_completed"] == 8

    asyncio.run(run())


def test_failed_candidate_side_and_failed_scenario_leave_other_work_intact(monkeypatch):
    async def baseline(*, mode, departure_time, **kwargs):
        return [walk_journey(departure_time)] if mode == TravelMode.WALK else []

    async def screen(request, *, end, **kwargs):
        if end == "ACCESS":
            raise GoogleRoutesError("upstream details")
        return CandidateSearchResult([candidate("bad", end), candidate("good", end)], 1)

    async def explore(request, scenario, *, departure_time, **kwargs):
        assert scenario.initial_candidate is None
        if scenario.final_candidate.station.id == "bad":
            raise GoogleRoutesError("upstream details")
        return [walk_journey(departure_time)]

    monkeypatch.setattr(planning_service, "explore_baseline", baseline)
    monkeypatch.setattr(planning_service, "find_driving_candidates_for_request", screen)
    monkeypatch.setattr(planning_service, "explore_transit_scenario", explore)
    result = asyncio.run(planning_service.explore_plan(
        planning_request(driving=DRIVE_LIMITS, transit={"maxTransfers": 0}),
        metrics=RequestMetrics(),
    ))

    assert result.is_partial
    assert len(result.journeys) == 2
    assert sorted(error.code for error in result.errors) == [
        "CANDIDATE_SEARCH_FAILED", "CANDIDATE_SEARCH_FAILED", "SCENARIO_ROUTING_FAILED",
    ]
    assert all(error.journeyId is None for error in result.errors)
    assert all("upstream details" not in error.message for error in result.errors)


@pytest.mark.parametrize("walk_finishes", [False, True])
def test_deadline_retains_completed_results_and_drains_active_http(monkeypatch, walk_finishes):
    monkeypatch.setattr(planning_service, "PLANNING_TIMEOUT_SECONDS", 0.1)
    aborted = []

    async def respond(request):
        body = json.loads(request.content)
        mode = body["travelMode"]
        if mode == "WALK" and walk_finishes:
            return httpx.Response(200, json={"routes": [{
                "duration": "600s", "distanceMeters": 1000,
                "legs": [{
                    "startLocation": body["origin"]["location"],
                    "endLocation": body["destination"]["location"],
                }],
            }]})
        try:
            await asyncio.Future()
        finally:
            aborted.append(mode)

    mock_google(monkeypatch, respond)
    metrics = RequestMetrics()
    result = asyncio.run(planning_service.explore_plan(
        planning_request(transit={"maxTransfers": 0}), metrics=metrics
    ))

    assert len(result.journeys) == int(walk_finishes)
    assert result.is_partial
    assert [error.code for error in result.errors] == ["PLANNING_TIMEOUT"]
    assert sorted(aborted) == (["TRANSIT"] if walk_finishes else ["TRANSIT", "WALK"])


def test_authentication_failure_stops_other_searches(monkeypatch):
    async def run():
        walk_started = asyncio.Event()
        walk_cancelled = asyncio.Event()

        async def respond(request):
            if json.loads(request.content)["travelMode"] == "TRANSIT":
                await walk_started.wait()
                return httpx.Response(403)
            try:
                walk_started.set()
                await asyncio.Future()
            finally:
                walk_cancelled.set()

        mock_google(monkeypatch, respond)
        metrics = RequestMetrics()
        with pytest.raises(GoogleRoutesAuthenticationError):
            await planning_service.explore_plan(
                planning_request(transit={"maxTransfers": 0}), metrics=metrics
            )
        assert walk_cancelled.is_set()
        assert metrics.snapshot()["outcome"] == "failed"

    asyncio.run(run())


def test_unlimited_access_failure_does_not_block_finite_egress(monkeypatch):
    monkeypatch.setattr(transfer_candidates, "load_stations", lambda: (STATION,))

    matrix_started = asyncio.Event()

    async def respond(request):
        body = json.loads(request.content)
        if request.url.path.endswith("computeRouteMatrix"):
            matrix_started.set()
            assert body["origins"] == [{
                "waypoint": {"location": {"latLng": {
                    "latitude": STATION.location.latitude, "longitude": STATION.location.longitude,
                }}}
            }]
            return httpx.Response(200, json=[
                {"condition": "ROUTE_EXISTS", "duration": "120s", "distanceMeters": 1000},
            ])
        if body["travelMode"] == "DRIVE":
            await matrix_started.wait()
            return httpx.Response(503)
        return httpx.Response(200, json={"routes": []})

    async def explore(request, scenario, *, departure_time, **kwargs):
        assert scenario.initial_candidate is None
        assert scenario.final_candidate.station.id == "a"
        return [walk_journey(departure_time)]

    mock_google(monkeypatch, respond)
    monkeypatch.setattr(planning_service, "explore_transit_scenario", explore)
    metrics = RequestMetrics()
    result = asyncio.run(planning_service.explore_plan(
        planning_request(
            driving={**DRIVE_LIMITS, "maxInitialSeconds": "NO_LIMIT"},
            transit={"maxTransfers": 0},
        ),
        metrics=metrics,
    ))

    assert len(result.journeys) == 1
    assert result.is_partial
    assert sorted(error.code for error in result.errors) == [
        "CANDIDATE_SEARCH_FAILED", "SCENARIO_ROUTING_FAILED",
    ]
    assert metrics.snapshot()["counters"]["google_requests"] == 4
