from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from app.config import PARKING_DURATION_SECONDS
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
) -> Route:

    arrival_time = departure_time + timedelta(
        seconds=duration_seconds
    )

    return Route(
        duration_seconds=duration_seconds,
        distance_meters=80000,
        start_location=BOARDING,
        end_location=DESTINATION,
        legs=[
            Leg(
                segments=[
                    Segment(
                        mode=TravelMode.TRANSIT,
                        duration_seconds=duration_seconds,
                        distance_meters=80000,
                        start_location=BOARDING,
                        end_location=DESTINATION,
                        transit_details=TransitDetails(
                            departure_stop=TransitStop(
                                location=BOARDING,
                            ),
                            arrival_stop=TransitStop(
                                location=DESTINATION,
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

    return compose_journey_alternatives(
        origin=ORIGIN,
        destination=DESTINATION,
        departure_time=DEPARTURE_TIME,
        boarding_location=BOARDING,
        route_cache=RouteRequestCache(budget),
    )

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
    assert budget.journeys_generated == 1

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
    


