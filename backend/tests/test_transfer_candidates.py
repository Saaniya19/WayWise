import asyncio
from datetime import datetime, timezone
from unittest.mock import create_autospec

import pytest
from pydantic import ValidationError

from app.models.candidates import TransferCandidateDistance, TransitStation
from app.models.common import Location
from app.models.candidates import DrivingLimit
from app.models.planning import NO_LIMIT, DrivingConstraint, TravelConstraints
from app.models.routing import Route, RouteResult, TravelMode
from app.services.constraint_filter import DRIVING_TIME_TOLERANCE_SECONDS
from app.services.google_routes_client import GoogleRoutesError
from app.services.route_request_cache import RouteRequestCache
from app.services.transfer_candidates import (
    find_driving_candidates_async,
    load_stations,
    parse_catalogue,
    resolve_no_limit_async,
    straight_line_km,
    straight_line_radius_km,
)


ORIGIN = Location(latitude=43.4643, longitude=-80.5204)       # Waterloo
DESTINATION = Location(latitude=43.6453, longitude=-79.3806)  # Union


def station(id, lat, lon, parking="free"):
    return TransitStation(
        id=id, name=id, location=Location(latitude=lat, longitude=lon),
        parkingStatus=parking,
    )


# Straight-line distances, roughly: Kitchener ~3 km from the origin,
# Guelph ~22 km, Milton ~53 km (and ~42 km from Union), Oshawa ~140 km.
# Union is at the destination.
KITCHENER = station("GO:KI", 43.4557, -80.4931)
GUELPH = station("GO:GL", 43.5452, -80.2489)
MILTON = station("GO:ML", 43.5180, -79.8737)
UNION = station("GO:UN", 43.6453, -79.3806, parking="none")
OSHAWA = station("GO:OS", 43.8706, -78.8848)
STATIONS = [KITCHENER, GUELPH, MILTON, UNION, OSHAWA]


class FakeMatrix:
    """Stands in for get_route_matrix. Drive time is 60 s per straight
    line km (about 60 km/h); distance is 1.3x the straight line.
    Stations whose id is in unreachable have no route; stations whose id
    is in errors could not be evaluated."""

    def __init__(self, unreachable=(), errors=()):
        self.calls = []
        self.unreachable = set(unreachable)
        self.errors = set(errors)

    def __call__(self, point, stations, end, mode):
        self.calls.append({"point": point, "stations": stations,
                           "end": end, "mode": mode})
        distances = []
        for station in stations:
            km = straight_line_km(point, station.location)
            if station.id in self.errors:
                status = "ERROR"
            elif station.id in self.unreachable:
                status = "NO_ROUTE"
            else:
                status = "OK"
            exists = status == "OK"
            distances.append(TransferCandidateDistance(
                station=station, end=end, mode=mode,
                routeStatus=status,
                durationSeconds=round(km * 60) if exists else None,
                distanceMeters=round(km * 1300) if exists else None,
            ))
        return distances


# Test adapters: exercise the production async API with a fake matrix.
# Return candidate lists so the original behavioural assertions stay intact.
def search_candidates(point, constraints, *, end, stations, route_matrix):
    cache = create_autospec(RouteRequestCache, instance=True)
    cache.get_route_matrix_async.side_effect = route_matrix
    result = asyncio.run(find_driving_candidates_async(
        point, constraints, end=end, route_cache=cache, stations=stations,
    ))
    return result.candidates


def search_origin_candidates(point, constraints, *, stations, route_matrix):
    return search_candidates(
        point, constraints, end="ACCESS", stations=stations,
        route_matrix=route_matrix,
    )


def search_destination_candidates(point, constraints, *, stations, route_matrix):
    return search_candidates(
        point, constraints, end="EGRESS", stations=stations,
        route_matrix=route_matrix,
    )


def resolve_limits(constraints, origin, destination, *, routes):
    cache = create_autospec(RouteRequestCache, instance=True)

    async def fetch(origin, destination, mode, departure_time):
        return routes(origin, destination, mode)

    cache.get_routes_async.side_effect = fetch
    result = asyncio.run(resolve_no_limit_async(
        constraints, origin, destination,
        departure_time=datetime(2030, 1, 1, tzinfo=timezone.utc),
        route_cache=cache,
    ))
    if constraints.driving is None or NO_LIMIT not in (
        constraints.driving.initialLimit, constraints.driving.finalLimit
    ):
        cache.get_routes_async.assert_not_awaited()
    return result


def time_limits(initial=None, final=None, parking=True):
    return TravelConstraints(driving=DrivingConstraint(
        limitType="TIME", requiresParking=parking,
        initialLimit=initial, finalLimit=final))


def distance_limits(initial=None, final=None, parking=True):
    return TravelConstraints(driving=DrivingConstraint(
        limitType="DISTANCE", requiresParking=parking,
        initialLimit=initial, finalLimit=final))


def ids(candidates):
    return [c.station.id for c in candidates]


def test_origin_time_limit_keeps_stations_within_limit():
    matrix = FakeMatrix()
    # 30 minutes: Kitchener (~3 min) and Guelph (~22 min) qualify.
    # Milton (~53 min) passes the generous pre-filter but not the real check.
    result = search_origin_candidates(
        ORIGIN, time_limits(initial=30 * 60), stations=STATIONS,
        route_matrix=matrix)

    assert ids(result) == ["GO:KI", "GO:GL"]
    assert all(c.end == "ACCESS" for c in result)
    assert result[0].durationSeconds < result[1].durationSeconds


def test_origin_requests_drive_from_origin_to_stations():
    matrix = FakeMatrix()
    search_origin_candidates(ORIGIN, time_limits(initial=30 * 60),
                           stations=STATIONS, route_matrix=matrix)

    [call] = matrix.calls
    assert call["point"] == ORIGIN
    assert call["end"] == "ACCESS"
    assert call["mode"] == TravelMode.DRIVE
    # Oshawa is far outside the straight-line radius, so it is never sent.
    assert OSHAWA not in call["stations"]


def test_destination_requests_drive_from_stations_to_destination():
    matrix = FakeMatrix()
    result = search_destination_candidates(
        DESTINATION, time_limits(final=50 * 60), stations=STATIONS,
        route_matrix=matrix)

    [call] = matrix.calls
    assert call["point"] == DESTINATION
    assert call["end"] == "EGRESS"
    assert "GO:ML" in ids(result)
    assert "GO:KI" not in ids(result)
    assert all(c.end == "EGRESS" for c in result)


def test_time_limit_allows_constraint_filter_tolerance():
    # Guelph is ~22 min away by the fake matrix.
    guelph_seconds = round(straight_line_km(ORIGIN, GUELPH.location) * 60)
    just_under = guelph_seconds - DRIVING_TIME_TOLERANCE_SECONDS + 1
    just_over = guelph_seconds - DRIVING_TIME_TOLERANCE_SECONDS - 1

    kept = search_origin_candidates(ORIGIN, time_limits(initial=just_under),
                                  stations=[GUELPH], route_matrix=FakeMatrix())
    dropped = search_origin_candidates(ORIGIN, time_limits(initial=just_over),
                                     stations=[GUELPH],
                                     route_matrix=FakeMatrix())
    assert ids(kept) == ["GO:GL"]
    assert dropped == []


def test_distance_limit_uses_real_road_distance():
    # Guelph: ~22 km straight line, ~29 km by the fake road distance.
    straight = straight_line_km(ORIGIN, GUELPH.location)
    road = straight * 1.3

    # Passes the straight-line pre-filter but fails on road distance.
    assert search_origin_candidates(
        ORIGIN, distance_limits(initial=(straight + road) / 2),
        stations=[GUELPH], route_matrix=FakeMatrix()) == []

    assert ids(search_origin_candidates(
        ORIGIN, distance_limits(initial=road + 1),
        stations=[GUELPH], route_matrix=FakeMatrix())) == ["GO:GL"]


def test_no_driving_constraint_returns_nothing():
    matrix = FakeMatrix()
    assert search_origin_candidates(ORIGIN, TravelConstraints(),
                                  stations=STATIONS,
                                  route_matrix=matrix) == []
    assert matrix.calls == []


def test_missing_limit_for_that_end_returns_nothing():
    matrix = FakeMatrix()
    constraints = time_limits(initial=30 * 60)
    assert search_destination_candidates(DESTINATION, constraints,
                                       stations=STATIONS,
                                       route_matrix=matrix) == []
    assert matrix.calls == []


def test_nothing_in_range_skips_google():
    matrix = FakeMatrix()
    assert search_origin_candidates(ORIGIN, time_limits(initial=60),
                                  stations=[MILTON],
                                  route_matrix=matrix) == []
    assert matrix.calls == []


def test_unreachable_station_is_dropped():
    matrix = FakeMatrix(unreachable={"GO:KI"})
    assert search_origin_candidates(ORIGIN, time_limits(initial=30 * 60),
                                  stations=[KITCHENER],
                                  route_matrix=matrix) == []


def test_drop_off_does_not_require_parking():
    near_union = Location(latitude=43.64, longitude=-79.39)
    drop_off = search_origin_candidates(
        near_union, time_limits(initial=10 * 60, parking=False),
        stations=STATIONS, route_matrix=FakeMatrix())

    assert ids(drop_off) == ["GO:UN"]
    assert drop_off[0].requiresParking is False
    assert drop_off[0].parkingLocation is None


def test_parking_only_applies_at_origin_end():
    result = search_destination_candidates(
        DESTINATION, time_limits(final=10 * 60), stations=STATIONS,
        route_matrix=FakeMatrix())

    # Union has no parking but is still a valid destination station.
    assert ids(result) == ["GO:UN"]
    assert result[0].requiresParking is False
    assert result[0].parkingLocation is None


@pytest.mark.parametrize("limit_type, limit, expected_km", [
    ("DISTANCE", 20, 20),
    ("TIME", 3600 - DRIVING_TIME_TOLERANCE_SECONDS, 130),
])
def test_straight_line_radius(limit_type, limit, expected_km):
    radius = straight_line_radius_km(
        DrivingLimit(value=limit, limitType=limit_type))
    assert radius == pytest.approx(expected_km)


def fake_routes(*routes):
    def call(origin, destination, mode):
        assert mode == TravelMode.DRIVE
        return RouteResult(routes=list(routes))
    return call


def test_resolve_no_limit_uses_fastest_direct_drive_time():
    constraints = resolve_limits(
        time_limits(initial=NO_LIMIT, final=600), ORIGIN, DESTINATION,
        routes=fake_routes(Route(duration_seconds=4000),
                           Route(duration_seconds=3600)))

    assert constraints.driving.initialLimit == 3600
    assert constraints.driving.finalLimit == 600


def test_resolve_no_limit_uses_direct_drive_distance():
    constraints = resolve_limits(
        distance_limits(final=NO_LIMIT), ORIGIN, DESTINATION,
        routes=fake_routes(Route(duration_seconds=3600,
                                 distance_meters=110_000)))

    assert constraints.driving.finalLimit == 110


def test_resolve_no_limit_without_road_route_uses_straight_line():
    constraints = resolve_limits(
        distance_limits(initial=NO_LIMIT), ORIGIN, DESTINATION,
        routes=fake_routes())

    assert constraints.driving.initialLimit == pytest.approx(
        straight_line_km(ORIGIN, DESTINATION))


def test_resolve_no_limit_skips_google_without_no_limit():
    constraints = time_limits(initial=600)

    def routes(**_):
        raise AssertionError("should not call Google")

    assert resolve_limits(
        constraints, ORIGIN, DESTINATION, routes=routes) is constraints


def test_unresolved_no_limit_raises():
    with pytest.raises(ValueError):
        search_origin_candidates(
            ORIGIN, time_limits(initial=NO_LIMIT), stations=STATIONS,
            route_matrix=FakeMatrix())


VALID_CATALOGUE = {
    "schemaVersion": "1.0",
    "transitStations": [{
        "id": "GO:AC", "name": "Acton GO", "latitude": 43.63,
        "longitude": -80.03, "services": ["GO"],
        "parking": {"status": "free"},
    }],
    "parkingSites": [{
        "id": "GO:AC:parking:main", "stationId": "GO:AC",
        "latitude": None, "longitude": None,
    }],
}


def test_parse_catalogue_uses_station_parking_status():
    [acton] = parse_catalogue(VALID_CATALOGUE)

    assert acton.parkingStatus == "free"
    assert not hasattr(acton, "parkingSiteId")


def test_unknown_parking_status_value_raises():
    data = {**VALID_CATALOGUE, "transitStations": [
        {**VALID_CATALOGUE["transitStations"][0],
         "parking": {"status": "None"}}]}
    with pytest.raises(ValidationError):
        parse_catalogue(data)


def test_station_without_parking_info_is_unknown():
    data = {**VALID_CATALOGUE, "transitStations": [
        {k: v for k, v in VALID_CATALOGUE["transitStations"][0].items()
         if k != "parking"}]}
    [acton] = parse_catalogue(data)

    assert acton.parkingStatus == "unknown"


@pytest.mark.parametrize("data", [
    {"schemaVersion": "1.0", "transitStation": []},          # misspelled key
    {"schemaVersion": "1.0"},                                 # missing key
    {"schemaVersion": "1.0", "transitStations": [{"id": "GO:AC"}]},
])
def test_malformed_catalogue_raises(data):
    with pytest.raises(ValidationError):
        parse_catalogue(data)


def test_real_catalogue_loads():
    stations = load_stations()
    assert len(stations) > 0
    assert all(isinstance(s, TransitStation) for s in stations)



def test_parking_filter_runs_before_google():
    matrix = FakeMatrix()
    near_union = Location(latitude=43.64, longitude=-79.39)
    result = search_origin_candidates(
        near_union, time_limits(initial=10 * 60), stations=STATIONS,
        route_matrix=matrix)

    # Union has no parking, so it's never sent to Google.
    assert result == []
    assert matrix.calls == []


def test_unknown_parking_is_kept():
    unknown = station("GO:KI", 43.4557, -80.4931, parking="unknown")
    result = search_origin_candidates(
        ORIGIN, time_limits(initial=30 * 60), stations=[unknown],
        route_matrix=FakeMatrix())

    assert ids(result) == ["GO:KI"]


def test_parking_location_is_station_when_parking_required():
    [candidate] = search_origin_candidates(
        ORIGIN, time_limits(initial=30 * 60), stations=[KITCHENER],
        route_matrix=FakeMatrix())

    assert candidate.requiresParking is True
    assert candidate.parkingLocation == KITCHENER.location


@pytest.mark.parametrize("constraints", [
    time_limits(initial=0, final=30 * 60),
    distance_limits(initial=0, final=30),
])
def test_zero_limit_means_no_driving(constraints):
    matrix = FakeMatrix()
    assert search_origin_candidates(ORIGIN, constraints, stations=STATIONS,
                                  route_matrix=matrix) == []
    assert matrix.calls == []


def test_error_station_is_dropped():
    result = search_origin_candidates(
        ORIGIN, time_limits(initial=30 * 60), stations=[KITCHENER, GUELPH],
        route_matrix=FakeMatrix(errors={"GO:GL"}))

    assert ids(result) == ["GO:KI"]


def test_all_errors_raises():
    with pytest.raises(GoogleRoutesError):
        search_origin_candidates(
            ORIGIN, time_limits(initial=30 * 60),
            stations=[KITCHENER, GUELPH],
            route_matrix=FakeMatrix(errors={"GO:KI", "GO:GL"}))


def test_all_no_route_returns_empty():
    assert search_origin_candidates(
        ORIGIN, time_limits(initial=30 * 60), stations=[KITCHENER, GUELPH],
        route_matrix=FakeMatrix(unreachable={"GO:KI", "GO:GL"})) == []
