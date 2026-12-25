
import asyncio
from datetime import datetime, timezone
from unittest.mock import create_autospec

import httpx
import pytest

from app.core.metrics import RequestMetrics
from app.models.candidates import TransferCandidateDistance, TransitStation
from app.models.common import Location
from app.models.planning import NO_LIMIT, DrivingConstraint, TravelConstraints
from app.models.routing import TravelMode
from app.services.google_routes_client import GoogleRoutesError
from app.services.route_request_cache import RouteRequestCache
from app.services.transfer_candidates import (
    find_driving_candidates_async,
    resolve_no_limit_async,
)


ORIGIN = Location(latitude=43.47, longitude=-80.54)
DESTINATION = Location(latitude=43.46, longitude=-80.48)
STATIONS = [
    TransitStation(id="a", name="A", location=ORIGIN, parkingStatus="none"),
    TransitStation(id="b", name="B", location=ORIGIN, parkingStatus="unknown"),
    TransitStation(id="c", name="C", location=DESTINATION, parkingStatus="free"),
]


@pytest.mark.parametrize(
    ("end", "point", "shortlist", "ordered_ids"),
    [
        ("ACCESS", ORIGIN, STATIONS[1:], ["b", "c"]),
        ("EGRESS", DESTINATION, STATIONS, ["b", "c", "a"]),
    ],
)
def test_async_driving_screens_parking_and_keeps_priority(
    end, point, shortlist, ordered_ids
):
    constraints = TravelConstraints(
        driving=DrivingConstraint(
            limitType="TIME",
            initialLimit=600,
            finalLimit=600,
        )
    )

    cache = create_autospec(RouteRequestCache, instance=True)
    cache.get_route_matrix_async.return_value = [
        TransferCandidateDistance(
            station=station,
            end=end,
            mode=TravelMode.DRIVE,
            routeStatus="OK",
            durationSeconds=600 if station.id == "a" else 120,
            distanceMeters=1000,
        )
        for station in reversed(shortlist)
    ]

    result = asyncio.run(find_driving_candidates_async(
        point,
        constraints,
        end=end,
        route_cache=cache,
        stations=STATIONS,
    ))

    cache.get_route_matrix_async.assert_awaited_once_with(
        point=point,
        stations=shortlist,
        end=end,
        mode=TravelMode.DRIVE,
    )

    assert [
        candidate.station.id for candidate in result.candidates
    ] == ordered_ids

    for candidate in result.candidates:
        assert candidate.requiresParking == (end == "ACCESS")
        assert candidate.parkingLocation == (
            candidate.station.location if end == "ACCESS" else None
        )

    assert result.failed_station_count == 0


def test_async_driving_keeps_successes_and_reports_matrix_errors():
    cache = create_autospec(RouteRequestCache, instance=True)
    cache.get_route_matrix_async.return_value = [
        TransferCandidateDistance(
            station=station,
            end="EGRESS",
            mode=TravelMode.DRIVE,
            routeStatus=status,
            durationSeconds=120 if status == "OK" else None,
        )
        for station, status in zip(STATIONS, ("OK", "ERROR", "NO_ROUTE"))
    ]

    constraints = TravelConstraints(
        driving=DrivingConstraint(
            limitType="TIME",
            finalLimit=600,
        )
    )

    result = asyncio.run(find_driving_candidates_async(
        DESTINATION,
        constraints,
        end="EGRESS",
        route_cache=cache,
        stations=STATIONS,
    ))

    assert [
        candidate.station.id for candidate in result.candidates
    ] == ["a"]

    assert result.failed_station_count == 1


@pytest.mark.parametrize("status", ["ERROR", "NO_ROUTE"])
def test_async_driving_distinguishes_total_matrix_error_from_no_route(status):
    cache = create_autospec(RouteRequestCache, instance=True)
    cache.get_route_matrix_async.return_value = [
        TransferCandidateDistance(
            station=STATIONS[0],
            end="EGRESS",
            mode=TravelMode.DRIVE,
            routeStatus=status,
        )
    ]

    constraints = TravelConstraints(
        driving=DrivingConstraint(
            limitType="TIME",
            finalLimit=600,
        )
    )

    def run():
        return asyncio.run(find_driving_candidates_async(
            DESTINATION,
            constraints,
            end="EGRESS",
            route_cache=cache,
            stations=STATIONS[:1],
        ))

    if status == "ERROR":
        with pytest.raises(
            GoogleRoutesError,
            match="could not evaluate any station",
        ):
            run()
    else:
        result = run()
        assert result.candidates == []
        assert result.failed_station_count == 0


def test_async_driving_skips_http_without_a_shortlist():
    cache = create_autospec(RouteRequestCache, instance=True)

    constraints = TravelConstraints(
        driving=DrivingConstraint(
            limitType="DISTANCE",
            finalLimit=0.1,
        )
    )

    result = asyncio.run(find_driving_candidates_async(
        DESTINATION,
        constraints,
        end="EGRESS",
        route_cache=cache,
        stations=STATIONS[:2],
    ))

    assert result.candidates == []
    cache.get_route_matrix_async.assert_not_awaited()


def test_async_no_limit_reuses_baseline_route_and_preserves_original_constraint(
    monkeypatch,
):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "test-key")

    constraints = TravelConstraints(
        driving=DrivingConstraint(
            limitType="TIME",
            initialLimit=NO_LIMIT,
            finalLimit=60,
        )
    )

    departure = datetime(2030, 1, 1, tzinfo=timezone.utc)
    metrics = RequestMetrics()

    def respond(request):
        return httpx.Response(
            200,
            json={"routes": [{"duration": "120s", "legs": []}]},
        )

    async def run():
        async with RouteRequestCache.for_planning(
            deadline=asyncio.get_running_loop().time() + 2,
            metrics=metrics,
            transport=httpx.MockTransport(respond),
        ) as cache:
            await cache.get_routes_async(
                ORIGIN,
                DESTINATION,
                TravelMode.DRIVE,
                departure,
            )

            return await resolve_no_limit_async(
                constraints,
                ORIGIN,
                DESTINATION,
                departure_time=departure,
                route_cache=cache,
            )

    resolved = asyncio.run(run())

    assert resolved.driving.initialLimit == 120
    assert resolved.driving.finalLimit == 60
    assert constraints.driving.initialLimit == NO_LIMIT
    assert metrics.snapshot()["counters"]["google_requests"] == 1
