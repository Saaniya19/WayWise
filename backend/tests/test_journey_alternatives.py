import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.config import PARKING_DURATION_SECONDS
from app.core.metrics import RequestMetrics
from app.models.common import Location
from app.models.routing import (
    Leg,
    Route,
    RouteResult,
    Segment,
    TransitDetails,
    TransitStop,
    TravelMode,
)
from app.services.exploration_budget import ExplorationBudget
from app.services.planning_service import explore_baseline
from app.services.route_request_cache import RouteRequestCache
from app.services.journey_alternatives import (
    compose_journey_alternatives,
)


ORIGIN = Location(
    latitude=43.4723,
    longitude=-80.5449,
)

BOARDING = Location(
    latitude=43.4555,
    longitude=-80.4785,
)

DESTINATION = Location(
    latitude=43.6453,
    longitude=-79.3806,
)

DEPARTURE_TIME = datetime(
    2026, 12, 4, 13, 0,
    tzinfo=timezone.utc,
)

MOCK_GET_ROUTES = (
    "app.services.route_request_cache.get_routes"
)


def make_driving_route(duration_seconds: int) -> Route:
    return Route(
        duration_seconds=duration_seconds,
        distance_meters=5000,
        start_location=ORIGIN,
        end_location=BOARDING,
    )


def make_transit_route(
    departure_time: datetime,
    duration_seconds: int,
    *,
    origin: Location = BOARDING,
    destination: Location = DESTINATION,
) -> Route:

    arrival_time = departure_time + timedelta(
        seconds=duration_seconds
    )

    return Route(
        duration_seconds=duration_seconds,
        distance_meters=80000,
        start_location=origin,
        end_location=destination,
        legs=[
            Leg(
                segments=[
                    Segment(
                        mode=TravelMode.TRANSIT,
                        duration_seconds=duration_seconds,
                        distance_meters=80000,
                        start_location=origin,
                        end_location=destination,
                        transit_details=TransitDetails(
                            departure_stop=TransitStop(
                                location=origin,
                            ),
                            arrival_stop=TransitStop(
                                location=destination,
                            ),
                            departure_time=departure_time,
                            arrival_time=arrival_time,
                            agency_name="GO Transit",
                            vehicle_type="TRAIN",
                        ),
                    )
                ]
            )
        ],
    )


@pytest.fixture
def driving_result():
    return RouteResult(
        routes=[
            make_driving_route(600),
            make_driving_route(900),
        ]
    )


def generate_journeys(
    budget: ExplorationBudget | None = None,
):
    if budget is None:
        budget = ExplorationBudget()

    cache = RouteRequestCache(budget)

    async def fetch_routes(origin, destination, mode, departure_time):
        return cache.get_routes(origin, destination, mode, departure_time)

    return asyncio.run(compose_journey_alternatives(
        origin=ORIGIN,
        destination=DESTINATION,
        departure_time=DEPARTURE_TIME,
        boarding_location=BOARDING,
        access_mode=TravelMode.DRIVE,
        fetch_routes=fetch_routes,
        max_journeys=budget.max_journeys,
    ))

def test_first_feasible_journey_is_not_fastest(
    driving_result,
):
    def mock_routes(
        origin,
        destination,
        mode,
        departure_time=None,
    ):
        if mode == TravelMode.DRIVE:
            return driving_result

        if mode == TravelMode.TRANSIT:

            first_access_arrival = (
                DEPARTURE_TIME
                + timedelta(
                    seconds=600 + PARKING_DURATION_SECONDS
                )
            )

            # The first driving alternative connects
            # to a slower transit service.
            duration = (
                3600
                if departure_time == first_access_arrival
                else 1800
            )

            return RouteResult(
                routes=[
                    make_transit_route(
                        departure_time,
                        duration,
                    )
                ]
            )

        return RouteResult()

    with patch(
        MOCK_GET_ROUTES,
        side_effect=mock_routes,
    ):
        journeys = generate_journeys()

    assert len(journeys) == 2

    assert (
        journeys[0].totalDurationSeconds
        > journeys[1].totalDurationSeconds
    )
    
    
def test_multiple_transit_alternatives():

    def mock_routes(
        origin,
        destination,
        mode,
        departure_time=None,
    ):
        if mode == TravelMode.DRIVE:
            return RouteResult(
                routes=[make_driving_route(600)]
            )

        if mode == TravelMode.TRANSIT:
            return RouteResult(
                routes=[
                    make_transit_route(
                        departure_time, 3600
                    ),
                    make_transit_route(
                        departure_time, 1800
                    ),
                ]
            )

        return RouteResult()

    with patch(
        MOCK_GET_ROUTES,
        side_effect=mock_routes,
    ) as mock:
        journeys = generate_journeys()

    assert len(journeys) == 2
    assert mock.call_count == 2

    assert (
        journeys[0].totalDurationSeconds
        > journeys[1].totalDurationSeconds
    )
    
    
def test_infeasible_alternative_is_skipped():

    def mock_routes(
        origin,
        destination,
        mode,
        departure_time=None,
    ):
        if mode == TravelMode.DRIVE:
            return RouteResult(
                routes=[make_driving_route(600)]
            )

        if mode == TravelMode.TRANSIT:
            return RouteResult(
                routes=[
                    # Train has already departed.
                    make_transit_route(
                        departure_time - timedelta(minutes=5),
                        3600,
                    ),

                    # Feasible train.
                    make_transit_route(
                        departure_time + timedelta(minutes=5),
                        1800,
                    ),
                ]
            )

        return RouteResult()

    with patch(
        MOCK_GET_ROUTES,
        side_effect=mock_routes,
    ):
        journeys = generate_journeys()

    assert len(journeys) == 1

    transit = next(
        segment
        for segment in journeys[0].segments
        if segment.kind == "TRANSIT"
    )

    assert transit.durationSeconds == 1800
    

def test_no_feasible_alternatives(driving_result):

    def mock_routes(
        origin,
        destination,
        mode,
        departure_time=None,
    ):
        if mode == TravelMode.DRIVE:
            return driving_result

        if mode == TravelMode.TRANSIT:
            return RouteResult(
                routes=[
                    make_transit_route(
                        departure_time - timedelta(minutes=5),
                        1800,
                    )
                ]
            )

        return RouteResult()

    with patch(
        MOCK_GET_ROUTES,
        side_effect=mock_routes,
    ):
        journeys = generate_journeys()

    assert journeys == []


def test_no_access_routes():
    with patch(
        MOCK_GET_ROUTES,
        return_value=RouteResult(),
    ) as mock:
        journeys = generate_journeys()

    assert journeys == []
    assert mock.call_count == 1
    

def test_journey_limit(driving_result):

    budget = ExplorationBudget(
        max_route_requests=15,
        max_journeys=1,
    )

    def mock_routes(
        origin,
        destination,
        mode,
        departure_time=None,
    ):
        if mode == TravelMode.DRIVE:
            return driving_result

        if mode == TravelMode.TRANSIT:
            return RouteResult(
                routes=[
                    make_transit_route(
                        departure_time, 1800
                    )
                ]
            )

        return RouteResult()

    with patch(
        MOCK_GET_ROUTES,
        side_effect=mock_routes,
    ) as mock:
        journeys = generate_journeys(budget)

    assert len(journeys) == 1

    # Lazy enumeration avoids requesting transit
    # for the second driving alternative.
    assert mock.call_count == 2
    

@pytest.mark.parametrize(
    "max_requests, expected_journeys",
    [
        (0, 0),
        (1, 0),
        (2, 1),
        (3, 2),
    ],
)
def test_route_request_limit(
    driving_result,
    max_requests,
    expected_journeys,
):
    budget = ExplorationBudget(
        max_route_requests=max_requests,
        max_journeys=10,
    )

    def mock_routes(
        origin,
        destination,
        mode,
        departure_time=None,
    ):
        if mode == TravelMode.DRIVE:
            return driving_result

        if mode == TravelMode.TRANSIT:
            return RouteResult(
                routes=[
                    make_transit_route(
                        departure_time, 1800
                    )
                ]
            )

        return RouteResult()

    with patch(
        MOCK_GET_ROUTES,
        side_effect=mock_routes,
    ) as mock:
        journeys = generate_journeys(budget)

    assert len(journeys) == expected_journeys
    assert mock.call_count == max_requests
    assert budget.route_requests == max_requests
    

def test_identical_transit_requests_are_cached():

    budget = ExplorationBudget(
        max_route_requests=2,
        max_journeys=10,
    )

    def mock_routes(
        origin,
        destination,
        mode,
        departure_time=None,
    ):
        if mode == TravelMode.DRIVE:
            # Different driving alternatives with identical
            # endpoints and durations.
            return RouteResult(
                routes=[
                    make_driving_route(600),
                    make_driving_route(600).model_copy(
                        update={"distance_meters": 5500}
                    ),
                ]
            )

        if mode == TravelMode.TRANSIT:
            return RouteResult(
                routes=[
                    make_transit_route(
                        departure_time, 1800
                    )
                ]
            )

        return RouteResult()

    with patch(
        MOCK_GET_ROUTES,
        side_effect=mock_routes,
    ) as mock:
        journeys = generate_journeys(budget)

    assert len(journeys) == 2

    # One driving request and one transit request.
    assert mock.call_count == 2
    assert budget.route_requests == 2
    

def test_access_alternative_limit(monkeypatch):

    monkeypatch.setattr(
        "app.services.journey_alternatives."
        "MAX_ACCESS_ROUTE_ALTERNATIVES",
        1,
    )

    def mock_routes(
        origin,
        destination,
        mode,
        departure_time=None,
    ):
        if mode == TravelMode.DRIVE:
            return RouteResult(
                routes=[
                    make_driving_route(600),
                    make_driving_route(900),
                ]
            )

        if mode == TravelMode.TRANSIT:
            return RouteResult(
                routes=[
                    make_transit_route(
                        departure_time, 1800
                    )
                ]
            )

        return RouteResult()

    with patch(
        MOCK_GET_ROUTES,
        side_effect=mock_routes,
    ) as mock:
        journeys = generate_journeys()

    assert len(journeys) == 1
    assert mock.call_count == 2


def test_transit_alternative_limit(monkeypatch):

    monkeypatch.setattr(
        "app.services.journey_alternatives."
        "MAX_TRANSIT_ROUTE_ALTERNATIVES",
        1,
    )

    def mock_routes(
        origin,
        destination,
        mode,
        departure_time=None,
    ):
        if mode == TravelMode.DRIVE:
            return RouteResult(
                routes=[make_driving_route(600)]
            )

        if mode == TravelMode.TRANSIT:
            return RouteResult(
                routes=[
                    make_transit_route(
                        departure_time, 3600
                    ),
                    make_transit_route(
                        departure_time, 1800
                    ),
                ]
            )

        return RouteResult()

    with patch(
        MOCK_GET_ROUTES,
        side_effect=mock_routes,
    ):
        journeys = generate_journeys()

    assert len(journeys) == 1


@pytest.mark.parametrize(
    ("mode", "expected_kind"),
    [(TravelMode.WALK, "WALK"), (TravelMode.DRIVE, "DRIVE"), (TravelMode.BICYCLE, "BIKE")],
)
def test_direct_baseline_composes_each_feasible_route(mode, expected_kind):
    route = Route(
        duration_seconds=600, distance_meters=5000,
        start_location=ORIGIN, end_location=DESTINATION,
    )
    fetch_routes = AsyncMock(return_value=RouteResult(routes=[
        route,
        route.model_copy(update={"end_location": BOARDING}),
        route.model_copy(update={"duration_seconds": 900}),
    ]))

    journeys = asyncio.run(explore_baseline(
        origin=ORIGIN, destination=DESTINATION, departure_time=DEPARTURE_TIME,
        mode=mode, fetch_routes=fetch_routes,
    ))

    assert [journey.segments[0].kind for journey in journeys] == [expected_kind, expected_kind]
    assert [journey.totalDurationSeconds for journey in journeys] == [600, 900]
    fetch_routes.assert_awaited_once_with(
        ORIGIN, DESTINATION, mode, DEPARTURE_TIME if mode == TravelMode.DRIVE else None
    )


def test_ordinary_transit_baseline_routes_door_to_door():
    fetch_routes = AsyncMock(return_value=RouteResult(routes=[
        make_transit_route(DEPARTURE_TIME, 1800, origin=ORIGIN),
        make_transit_route(DEPARTURE_TIME, 1920, origin=ORIGIN),
    ]))

    journeys = asyncio.run(explore_baseline(
        origin=ORIGIN, destination=DESTINATION, departure_time=DEPARTURE_TIME,
        mode=TravelMode.TRANSIT, fetch_routes=fetch_routes,
    ))

    assert [journey.totalDurationSeconds for journey in journeys] == [1800, 1920]
    fetch_routes.assert_awaited_once_with(
        ORIGIN, DESTINATION, TravelMode.TRANSIT, DEPARTURE_TIME
    )


@pytest.mark.parametrize(
    ("access", "egress"),
    [
        (TravelMode.DRIVE, None),
        (None, TravelMode.BICYCLE),
        (TravelMode.DRIVE, TravelMode.BICYCLE),
        (None, TravelMode.DRIVE),
    ],
)
def test_async_scenario_routes_use_previous_legs_arrival(access, egress):
    alighting = Location(latitude=43.637, longitude=-79.387) if egress else DESTINATION
    boarding = BOARDING if access else ORIGIN
    transit_start = DEPARTURE_TIME
    if access:
        transit_start += timedelta(seconds=600 + PARKING_DURATION_SECONDS)
    recorded_calls = []

    async def respond(origin, destination, mode, departure_time):
        recorded_calls.append((origin, destination, mode, departure_time))
        if mode == TravelMode.DRIVE and origin == ORIGIN:
            return RouteResult(routes=[make_driving_route(600)])
        if mode == TravelMode.TRANSIT:
            return RouteResult(routes=[
                make_transit_route(
                    departure_time, 1800, origin=boarding, destination=alighting
                )
            ])
        assert mode == egress
        return RouteResult(routes=[Route(
            duration_seconds=120, distance_meters=800,
            start_location=alighting, end_location=DESTINATION,
        )])

    journeys = asyncio.run(compose_journey_alternatives(
        origin=ORIGIN, destination=DESTINATION, departure_time=DEPARTURE_TIME,
        boarding_location=BOARDING if access else None, access_mode=access,
        alighting_location=alighting if egress else None, egress_mode=egress,
        fetch_routes=respond,
    ))

    assert len(journeys) == 1
    calls = []
    if access:
        calls.append((ORIGIN, BOARDING, TravelMode.DRIVE, DEPARTURE_TIME))
    calls.append((boarding, alighting, TravelMode.TRANSIT, transit_start))
    if egress:
        transit_arrival = transit_start + timedelta(seconds=1800)
        calls.append((
            alighting, DESTINATION, egress,
            transit_arrival if egress == TravelMode.DRIVE else None,
        ))
        assert journeys[0].segments[-1].startTime == transit_arrival
    assert recorded_calls == calls



def test_baseline_can_reuse_the_request_scoped_async_cache(monkeypatch):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "test-key")
    metrics = RequestMetrics()

    def respond(request):
        return httpx.Response(200, json={"routes": [{
            "duration": "600s", "distanceMeters": 5000, "legs": [{
                "startLocation": {"latLng": {
                    "latitude": ORIGIN.latitude, "longitude": ORIGIN.longitude,
                }},
                "endLocation": {"latLng": {
                    "latitude": DESTINATION.latitude, "longitude": DESTINATION.longitude,
                }},
                "steps": [{"travelMode": "WALK"}],
            }],
        }]})

    async def run():
        async with RouteRequestCache.for_planning(
            deadline=asyncio.get_running_loop().time() + 2,
            metrics=metrics,
            transport=httpx.MockTransport(respond),
        ) as cache:
            for _ in range(2):
                journeys = await explore_baseline(
                    origin=ORIGIN, destination=DESTINATION, departure_time=DEPARTURE_TIME,
                    mode=TravelMode.WALK, fetch_routes=cache.get_routes_async,
                )
                assert [journey.totalDurationSeconds for journey in journeys] == [600]

    asyncio.run(run())
    assert metrics.snapshot()["counters"]["google_requests"] == 1
    assert metrics.snapshot()["counters"]["route_cache_hits"] == 1



def test_transit_cap_counts_feasible_alternatives():
    expired = make_transit_route(DEPARTURE_TIME - timedelta(minutes=1), 1800, origin=ORIGIN)
    usable = [
        make_transit_route(DEPARTURE_TIME, duration, origin=ORIGIN)
        for duration in (1800, 1900, 2000, 2100)
    ]
    fetch_routes = AsyncMock(return_value=RouteResult(routes=[expired] * 3 + usable))

    journeys = asyncio.run(explore_baseline(
        origin=ORIGIN, destination=DESTINATION, departure_time=DEPARTURE_TIME,
        mode=TravelMode.TRANSIT, fetch_routes=fetch_routes,
    ))

    assert [journey.totalDurationSeconds for journey in journeys] == [1800, 1900, 2000]
    fetch_routes.assert_awaited_once()
