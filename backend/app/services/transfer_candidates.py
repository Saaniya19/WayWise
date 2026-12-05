'''Find transit stations within the user's driving limits of the origin
(ACCESS) and destination (EGRESS).'''

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from haversine import Unit, haversine

from app.config import MAX_DRIVING_SPEED_KMH, TRANSIT_CATALOGUE_PATH
from app.models.candidates import (
    CandidateEnd,
    DrivingLimit,
    TransferCandidate,
    TransferCandidateDistance,
    TransitStation,
)
from app.models.catalogue import TransitCatalogue
from app.models.common import Location
from app.models.planning import NO_LIMIT, DrivingConstraint, NoLimit, PlanningRequest, TravelConstraints
from app.models.routing import RouteResult, TravelMode
from app.services.constraint_filter import DRIVING_TIME_TOLERANCE_SECONDS
from app.services.google_routes_client import (
    GoogleRoutesError,
    get_route_matrix,
    get_routes,
)
from app.services.route_request_cache import RouteRequestCache


# "unknown" is kept on purpose.
NO_PARKING_STATUSES = {"none"}

RouteMatrixFn = Callable[..., list[TransferCandidateDistance]]


def parse_catalogue(data: dict) -> list[TransitStation]:
    catalogue = TransitCatalogue.model_validate(data)

    return [
        TransitStation(
            id=raw.id,
            name=raw.name,
            location=Location(
                latitude=raw.latitude,
                longitude=raw.longitude,
                name=raw.name,
            ),
            services=raw.services,
            parkingStatus=raw.parking.status if raw.parking else "unknown",
        )
        for raw in catalogue.transitStations
    ]


@lru_cache(maxsize=1)
def load_stations(
    path: Path = TRANSIT_CATALOGUE_PATH,
) -> tuple[TransitStation, ...]:
    with open(path, encoding="utf-8") as f:
        return tuple(parse_catalogue(json.load(f)))


def straight_line_km(a: Location, b: Location) -> float:
    return haversine(
        (a.latitude, a.longitude), (b.latitude, b.longitude), unit=Unit.KILOMETERS
    )


def _driving_limit_value(
    driving: DrivingConstraint, end: CandidateEnd
) -> float | NoLimit | None:
    if driving.limitType == "TIME":
        return driving.maxInitialSeconds if end == "ACCESS" else driving.maxFinalSeconds
    return driving.maxInitialKm if end == "ACCESS" else driving.maxFinalKm


def _driving_limit(
    constraints: TravelConstraints, end: CandidateEnd
) -> DrivingLimit | None:
    """None means no driving at that end."""
    driving = constraints.driving
    if driving is None:
        return None

    value = _driving_limit_value(driving, end)
    if value is None:
        return None

    if value == NO_LIMIT:
        raise ValueError("Call resolve_no_limit before finding candidates")

    return DrivingLimit(value=value, limitType=driving.limitType)


def straight_line_radius_km(limit: DrivingLimit) -> float:
    """Farthest straight-line distance a station can be within the limit."""
    if limit.limitType == "DISTANCE":
        return limit.value

    max_seconds = limit.value + DRIVING_TIME_TOLERANCE_SECONDS
    return MAX_DRIVING_SPEED_KMH * max_seconds / 3600


def _within_limit(
    distance: TransferCandidateDistance, limit: DrivingLimit
) -> bool:
    # Distance uses Google's chosen (fastest) route, not the shortest.
    if distance.routeStatus != "OK" or distance.durationSeconds is None:
        return False

    if limit.limitType == "TIME":
        # Same tolerance as the constraint filter.
        return (
            distance.durationSeconds
            <= limit.value + DRIVING_TIME_TOLERANCE_SECONDS
        )

    if distance.distanceMeters is None:
        return False

    return distance.distanceMeters / 1000 <= limit.value


def _shortlist_stations(
    point: Location,
    limit: DrivingLimit,
    requires_parking: bool,
    stations: Sequence[TransitStation] | None,
) -> list[TransitStation]:
    if stations is None:
        stations = load_stations()

    radius_km = straight_line_radius_km(limit)
    return [
        station for station in stations
        if not (
            requires_parking
            and station.parkingStatus in NO_PARKING_STATUSES
        )
        and straight_line_km(point, station.location) <= radius_km
    ]


def _build_candidates(
    distances: list[TransferCandidateDistance],
    end: CandidateEnd,
    limit: DrivingLimit,
    requires_parking: bool,
) -> list[TransferCandidate]:
    if distances and all(d.routeStatus == "ERROR" for d in distances):
        raise GoogleRoutesError(
            "Google Route Matrix could not evaluate any station"
        )

    candidates = [
        TransferCandidate(
            station=distance.station,
            end=end,
            requiresParking=requires_parking,
            parkingLocation=(
                distance.station.location if requires_parking else None
            ),
            durationSeconds=distance.durationSeconds,
            distanceMeters=distance.distanceMeters,
        )
        for distance in distances
        if _within_limit(distance, limit)
    ]

    # Sort by quickest first for stable order
    candidates.sort(key=lambda c: (c.durationSeconds, c.station.id))
    return candidates


def _find_candidates(
    point: Location,
    end: CandidateEnd,
    constraints: TravelConstraints,
    stations: Sequence[TransitStation] | None,
    route_matrix: RouteMatrixFn,
) -> list[TransferCandidate]:
    driving = constraints.driving
    limit = _driving_limit(constraints, end)
    if driving is None or limit is None:
        return []

    requires_parking = driving.requiresParking and end == "ACCESS"
    shortlist = _shortlist_stations(point, limit, requires_parking, stations)
    if not shortlist:
        return []

    distances = route_matrix(
        point=point, stations=shortlist, end=end, mode=TravelMode.DRIVE
    )
    return _build_candidates(distances, end, limit, requires_parking)


@dataclass
class CandidateSearchResult:
    candidates: list[TransferCandidate]
    failed_station_count: int = 0


async def find_driving_candidates_async(
    point: Location,
    constraints: TravelConstraints,
    *,
    end: CandidateEnd,
    route_cache: RouteRequestCache,
    stations: Sequence[TransitStation] | None = None,
) -> CandidateSearchResult:
    """Screen one end through shared Matrix routing and report failed stations."""
    driving = constraints.driving
    limit = _driving_limit(constraints, end)
    if driving is None or limit is None:
        return CandidateSearchResult([])

    requires_parking = driving.requiresParking and end == "ACCESS"
    shortlist = _shortlist_stations(point, limit, requires_parking, stations)
    if not shortlist:
        return CandidateSearchResult([])

    distances = await route_cache.get_route_matrix_async(
        point=point, stations=shortlist, end=end, mode=TravelMode.DRIVE
    )
    return CandidateSearchResult(
        candidates=_build_candidates(distances, end, limit, requires_parking),
        failed_station_count=sum(distance.routeStatus == "ERROR" for distance in distances),
    )


def _no_limit_fields(driving: DrivingConstraint) -> list[str]:
    fields = (
        ("maxInitialSeconds", "maxFinalSeconds") if driving.limitType == "TIME"
        else ("maxInitialKm", "maxFinalKm")
    )
    return [field for field in fields if getattr(driving, field) == NO_LIMIT]


def _resolve_from_direct_drive(
    driving: DrivingConstraint,
    fields: list[str],
    origin: Location,
    destination: Location,
    result: RouteResult,
) -> DrivingConstraint:
    is_time = driving.limitType == "TIME"
    timed = [r for r in result.routes if r.duration_seconds is not None]
    straight_km = straight_line_km(origin, destination)

    if timed:
        fastest = min(timed, key=lambda r: r.duration_seconds)
        km = (
            fastest.distance_meters / 1000
            if fastest.distance_meters is not None else straight_km
        )
        value = fastest.duration_seconds if is_time else km
    else:
        # No road route (e.g. Toronto Islands): straight line at top speed.
        value = (
            round(straight_km / MAX_DRIVING_SPEED_KMH * 3600) if is_time
            else straight_km
        )

    return driving.model_copy(update={field: value for field in fields})


def resolve_no_limit(
    constraints: TravelConstraints,
    origin: Location,
    destination: Location,
    routes: Callable[..., RouteResult] = get_routes,
) -> TravelConstraints:
    """Replace NO_LIMIT with the direct drive from origin to destination."""
    driving = constraints.driving
    if driving is None or not (fields := _no_limit_fields(driving)):
        return constraints

    result = routes(origin=origin, destination=destination, mode=TravelMode.DRIVE)
    resolved = _resolve_from_direct_drive(driving, fields, origin, destination, result)
    return constraints.model_copy(update={"driving": resolved})


async def resolve_no_limit_async(
    constraints: TravelConstraints,
    origin: Location,
    destination: Location,
    *,
    departure_time: datetime,
    route_cache: RouteRequestCache,
) -> TravelConstraints:
    """Use the cached direct drive to resolve bounds for candidate screening."""
    driving = constraints.driving
    if driving is None or not (fields := _no_limit_fields(driving)):
        return constraints

    result = await route_cache.get_routes_async(
        origin=origin,
        destination=destination,
        mode=TravelMode.DRIVE,
        departure_time=departure_time,
    )
    resolved = _resolve_from_direct_drive(driving, fields, origin, destination, result)
    return constraints.model_copy(update={"driving": resolved})


async def find_driving_candidates_for_request(
    request: PlanningRequest,
    *,
    end: CandidateEnd,
    departure_time: datetime,
    route_cache: RouteRequestCache,
) -> CandidateSearchResult:
    """Resolve the direct-drive bound only when this end depends on it."""
    constraints = request.constraints
    driving = constraints.driving
    if driving is not None and _driving_limit_value(driving, end) == NO_LIMIT:
        constraints = await resolve_no_limit_async(
            constraints, request.origin, request.destination,
            departure_time=departure_time, route_cache=route_cache,
        )

    point = request.origin if end == "ACCESS" else request.destination
    return await find_driving_candidates_async(
        point, constraints, end=end, route_cache=route_cache
    )


def find_origin_candidates(
    origin: Location,
    constraints: TravelConstraints,
    stations: Sequence[TransitStation] | None = None,
    route_matrix: RouteMatrixFn = get_route_matrix,
) -> list[TransferCandidate]:
    """Stations the user can drive to from the origin within the limit."""
    return _find_candidates(
        origin, "ACCESS", constraints, stations, route_matrix
    )


def find_destination_candidates(
    destination: Location,
    constraints: TravelConstraints,
    stations: Sequence[TransitStation] | None = None,
    route_matrix: RouteMatrixFn = get_route_matrix,
) -> list[TransferCandidate]:
    """Stations the user can drive from to the destination within the limit."""
    return _find_candidates(
        destination, "EGRESS", constraints, stations, route_matrix
    )
