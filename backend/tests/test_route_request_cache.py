from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from app.models.common import Location
from app.models.routing import Route, RouteResult, TravelMode
from app.services.exploration_budget import ExplorationBudget
from app.services.google_routes_client import GoogleRoutesError
from app.services.route_request_cache import RouteRequestCache


ORIGIN = Location(
    latitude=43.4723,
    longitude=-80.5449,
)

DESTINATION = Location(
    latitude=43.4555,
    longitude=-80.4785,
)

DEPARTURE_TIME = datetime(
    2026, 12, 4, 13, 0, tzinfo=timezone.utc
)

MOCK_GET_ROUTES = (
    "app.services.route_request_cache.get_routes"
)


@pytest.fixture
def route_result():
    return RouteResult(
        routes=[
            Route(
                duration_seconds=600,
                distance_meters=5000,
                start_location=ORIGIN,
                end_location=DESTINATION,
            )
        ]
    )


def test_identical_requests_use_cache(route_result):
    budget = ExplorationBudget(max_route_requests=5)
    cache = RouteRequestCache(budget)

    with patch(
        MOCK_GET_ROUTES,
        return_value=route_result,
    ) as mock:

        first = cache.get_routes(
            ORIGIN, DESTINATION, TravelMode.DRIVE
        )

        second = cache.get_routes(
            ORIGIN, DESTINATION, TravelMode.DRIVE
        )

        assert first == route_result
        assert second == route_result
        assert mock.call_count == 1
        assert budget.route_requests == 1


@pytest.mark.parametrize(
    "origin,destination,mode,departure_time",
    [
        (
            Location(latitude=43.48, longitude=-80.54),
            DESTINATION,
            TravelMode.DRIVE,
            DEPARTURE_TIME,
        ),
        (
            ORIGIN,
            Location(latitude=43.46, longitude=-80.48),
            TravelMode.DRIVE,
            DEPARTURE_TIME,
        ),
        (
            ORIGIN,
            DESTINATION,
            TravelMode.TRANSIT,
            DEPARTURE_TIME,
        ),
        (
            ORIGIN,
            DESTINATION,
            TravelMode.DRIVE,
            DEPARTURE_TIME + timedelta(minutes=10),
        ),
    ],
)
def test_different_requests_do_not_share_cache(
    route_result,
    origin,
    destination,
    mode,
    departure_time,
):
    budget = ExplorationBudget(max_route_requests=5)
    cache = RouteRequestCache(budget)

    with patch(
        MOCK_GET_ROUTES,
        return_value=route_result,
    ) as mock:

        cache.get_routes(
            ORIGIN,
            DESTINATION,
            TravelMode.DRIVE,
            DEPARTURE_TIME,
        )

        cache.get_routes(
            origin,
            destination,
            mode,
            departure_time,
        )

        assert mock.call_count == 2
        assert budget.route_requests == 2


def test_different_transit_departure_times(route_result):
    budget = ExplorationBudget(max_route_requests=5)
    cache = RouteRequestCache(budget)

    with patch(
        MOCK_GET_ROUTES,
        return_value=route_result,
    ) as mock:

        cache.get_routes(
            ORIGIN,
            DESTINATION,
            TravelMode.TRANSIT,
            DEPARTURE_TIME,
        )

        cache.get_routes(
            ORIGIN,
            DESTINATION,
            TravelMode.TRANSIT,
            DEPARTURE_TIME + timedelta(minutes=10),
        )

        assert mock.call_count == 2
        assert budget.route_requests == 2


def test_empty_route_result_is_cached():
    budget = ExplorationBudget(max_route_requests=5)
    cache = RouteRequestCache(budget)

    empty_result = RouteResult(routes=[])

    with patch(
        MOCK_GET_ROUTES,
        return_value=empty_result,
    ) as mock:

        first = cache.get_routes(
            ORIGIN, DESTINATION, TravelMode.WALK
        )

        second = cache.get_routes(
            ORIGIN, DESTINATION, TravelMode.WALK
        )

        assert first == empty_result
        assert second == empty_result
        assert mock.call_count == 1
        assert budget.route_requests == 1


def test_budget_exhausted_cache_miss(route_result):
    budget = ExplorationBudget(max_route_requests=1)
    cache = RouteRequestCache(budget)

    with patch(
        MOCK_GET_ROUTES,
        return_value=route_result,
    ) as mock:

        first = cache.get_routes(
            ORIGIN, DESTINATION, TravelMode.DRIVE
        )

        second = cache.get_routes(
            ORIGIN, DESTINATION, TravelMode.WALK
        )

        assert first == route_result
        assert second is None
        assert mock.call_count == 1
        assert budget.route_requests == 1


def test_budget_exhausted_cache_hit(route_result):
    budget = ExplorationBudget(max_route_requests=1)
    cache = RouteRequestCache(budget)

    with patch(
        MOCK_GET_ROUTES,
        return_value=route_result,
    ) as mock:

        first = cache.get_routes(
            ORIGIN, DESTINATION, TravelMode.DRIVE
        )

        assert not budget.can_request_route()

        second = cache.get_routes(
            ORIGIN, DESTINATION, TravelMode.DRIVE
        )

        assert first == route_result
        assert second == route_result
        assert mock.call_count == 1
        assert budget.route_requests == 1


def test_equivalent_timezones_use_cache(route_result):
    budget = ExplorationBudget(max_route_requests=5)
    cache = RouteRequestCache(budget)

    eastern_time = DEPARTURE_TIME.astimezone(
        timezone(timedelta(hours=-5))
    )

    with patch(
        MOCK_GET_ROUTES,
        return_value=route_result,
    ) as mock:

        cache.get_routes(
            ORIGIN,
            DESTINATION,
            TravelMode.TRANSIT,
            DEPARTURE_TIME,
        )

        cache.get_routes(
            ORIGIN,
            DESTINATION,
            TravelMode.TRANSIT,
            eastern_time,
        )

        assert mock.call_count == 1
        assert budget.route_requests == 1


def test_naive_departure_time_rejected():
    budget = ExplorationBudget(max_route_requests=5)
    cache = RouteRequestCache(budget)

    with patch(MOCK_GET_ROUTES) as mock:
        with pytest.raises(ValueError):
            cache.get_routes(
                ORIGIN,
                DESTINATION,
                TravelMode.TRANSIT,
                DEPARTURE_TIME.replace(tzinfo=None),
            )

        mock.assert_not_called()
        assert budget.route_requests == 0


def test_cache_instances_do_not_share_state(route_result):
    first_budget = ExplorationBudget(max_route_requests=5)
    second_budget = ExplorationBudget(max_route_requests=5)

    first_cache = RouteRequestCache(first_budget)
    second_cache = RouteRequestCache(second_budget)

    with patch(
        MOCK_GET_ROUTES,
        return_value=route_result,
    ) as mock:

        first_cache.get_routes(
            ORIGIN, DESTINATION, TravelMode.DRIVE
        )

        second_cache.get_routes(
            ORIGIN, DESTINATION, TravelMode.DRIVE
        )

        assert mock.call_count == 2
        assert first_budget.route_requests == 1
        assert second_budget.route_requests == 1


def test_failed_requests_are_not_cached(route_result):
    budget = ExplorationBudget(max_route_requests=2)
    cache = RouteRequestCache(budget)

    with patch(
        MOCK_GET_ROUTES,
        side_effect=[
            GoogleRoutesError("Request failed"),
            route_result,
        ],
    ) as mock:

        with pytest.raises(GoogleRoutesError):
            cache.get_routes(
                ORIGIN, DESTINATION, TravelMode.DRIVE
            )

        result = cache.get_routes(
            ORIGIN, DESTINATION, TravelMode.DRIVE
        )

        assert result == route_result
        assert mock.call_count == 2
        assert budget.route_requests == 2
