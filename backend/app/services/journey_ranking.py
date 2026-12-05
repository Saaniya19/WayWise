import json
from collections.abc import Iterable
from datetime import timezone

from app.models.common import Location
from app.models.journey import Journey


def _coordinates(location: Location) -> tuple[float, float]:
    return location.latitude, location.longitude


def _route_key(journey: Journey) -> str:
    """Represent the ordered movements, geometry and times, excluding generated IDs."""
    segments = []
    for segment in journey.segments:
        details = segment.transitDetails
        transit = None
        if details is not None:
            transit = (
                details.agencyName, details.routeShortName, details.serviceName,
                details.vehicleType, details.headsign, details.timingBasis,
                _coordinates(details.boardingStop), _coordinates(details.alightingStop),
            )

        segments.append((
            segment.kind, _coordinates(segment.startLocation), _coordinates(segment.endLocation),
            segment.startTime.astimezone(timezone.utc).isoformat(),
            segment.endTime.astimezone(timezone.utc).isoformat(),
            segment.distanceMeters, segment.encodedPolyline, transit,
        ))

    return json.dumps(segments, separators=(",", ":"))


def rank_journeys(
    journeys: Iterable[Journey],
    max_results: int | None = None,
) -> list[Journey]:
    """Deduplicate valid journeys, then order by duration, transfers and walking.

    Use route characteristics for the final tie-break. An omitted maximum keeps
    all unique journeys, and an explicit maximum is applied after ranking.
    """
    if max_results is not None and max_results < 0:
        raise ValueError("max_results must be non-negative")

    unique: dict[str, Journey] = {}
    for journey in journeys:
        key = _route_key(journey)
        previous = unique.get(key)
        # Duplicate records can carry different IDs. Choose a stable representative.
        if previous is None or journey.id < previous.id:
            unique[key] = journey

    def ranking_key(item: tuple[str, Journey]) -> tuple[int, int, int, str]:
        route_key, journey = item
        walking_seconds = sum(
            segment.durationSeconds for segment in journey.segments if segment.kind == "WALK"
        )
        return journey.totalDurationSeconds, journey.transferCount, walking_seconds, route_key

    ranked = sorted(unique.items(), key=ranking_key)
    return [journey for _, journey in ranked[:max_results]]
