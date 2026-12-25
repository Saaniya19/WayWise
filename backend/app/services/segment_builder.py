from datetime import datetime, timedelta, timezone
from uuid import uuid4
from pydantic import ValidationError

from app.models.common import Location
from app.models.journey import (
    JourneySegment,
    SegmentKind,
    TransitDetails,
)
from app.config import (
    PARKING_DURATION_SECONDS,
    DROP_OFF_ACCESS_BUFFER_SECONDS,
    SEGMENT_CONTINUITY_TOLERANCE_METERS,
)
from app.utils.geometry import locations_within_tolerance
from app.models.diagnostics import record_rejection
from app.models.routing import Route, TravelMode
from app.utils.geometry import merge_polylines

_MOVEMENT_KINDS: dict[TravelMode, SegmentKind] = {
    TravelMode.WALK: "WALK",
    TravelMode.DRIVE: "DRIVE",
    TravelMode.BICYCLE: "BIKE",
}
MOVEMENT_MODES = frozenset(_MOVEMENT_KINDS)

def create_segment(
    kind: SegmentKind,
    start_location: Location,
    end_location: Location,
    start_time: datetime,
    duration_seconds: int,
    distance_meters: float | None = None,
    encoded_polyline: str | None = None,
    transit_details: TransitDetails | None = None,
) -> JourneySegment:
    """Create a journey segment from explicitly supplied values."""

    return JourneySegment(
        id=str(uuid4()),
        kind=kind,
        startLocation=start_location,
        endLocation=end_location,
        startTime=start_time,
        endTime=start_time + timedelta(seconds=duration_seconds),
        durationSeconds=duration_seconds,
        distanceMeters=distance_meters,
        encodedPolyline=encoded_polyline,
        transitDetails=transit_details,
    )

def validate_route_endpoints(
    route: Route, origin: Location, destination: Location,
    *,
    rejections: list[str] | None = None,
) -> tuple[Location, Location] | None:
    start, end = route.start_location, route.end_location
    if start is None or end is None:
        record_rejection("Rejecting route: missing endpoints", rejections)
        return None
    if not (
        locations_within_tolerance(origin, start)
        and locations_within_tolerance(destination, end)
    ):
        record_rejection("Rejecting route: endpoint exceeds snapping tolerance", rejections)
        return None
    return start, end

def segments_are_continuous(segments: list[JourneySegment]) -> bool:
    """Check whether neighboring segments connect in time and location."""
    return all(
        first.endTime == second.startTime
        and locations_within_tolerance(
            first.endLocation,
            second.startLocation,
            SEGMENT_CONTINUITY_TOLERANCE_METERS,
        )
        for first, second in zip(segments, segments[1:])
    )


def build_movement_segment(
    *,
    origin: Location,
    destination: Location,
    start_time: datetime,
    mode: TravelMode,
    route: Route,
    rejections: list[str] | None = None,
) -> JourneySegment | None:
    """Convert an entire single-mode route into a JourneySegment.

    Supports walking, driving, and biking routes used in direct journeys,
    access to transit, walking connectors, and egress from transit.

    Validates route timing, transportation mode, duration, distance,
    and geographical endpoints before constructing the segment.

    Returns None if the route is invalid. Does not handle mixed-mode
    transit routes or individual steps within a transit route.
    """
    # Validate and normalize the start time.
    if start_time.utcoffset() is None:
        raise ValueError("start_time must be timezone-aware")

    start_time = start_time.astimezone(
        timezone.utc
    ).replace(microsecond=0)

    # Ensure every route step matches the requested mode.
    if any(
        step.mode != mode
        for leg in route.legs
        for step in leg.segments
    ):
        record_rejection(
            "Rejecting movement route: step mode differs from requested mode",
            rejections,
        )
        return None

    # Validate duration and distance.
    if (
        route.duration_seconds is None
        or route.duration_seconds < 0
        or route.distance_meters is None
    ):
        record_rejection(
            "Rejecting movement route: missing or invalid duration or distance",
            rejections,
        )
        return None

    # Validate geographical endpoints.
    endpoints = validate_route_endpoints(
        route, origin, destination, rejections=rejections
    )

    if endpoints is None:
        return None

    start, end = endpoints

    # Construct the segment.
    try:
        return create_segment(
            kind=_MOVEMENT_KINDS[mode],
            start_location=start,
            end_location=end,
            start_time=start_time,
            duration_seconds=route.duration_seconds,
            distance_meters=route.distance_meters,
            encoded_polyline=route.encoded_polyline,
        )

    except ValidationError:
        record_rejection(
            "Rejecting movement route: invalid segment fields",
            rejections,
        )
        return None

def build_parking_or_dropoff_segment(
    drive_segment: JourneySegment,
    requires_parking: bool,
) -> JourneySegment:

    return create_segment(
        kind="PARK" if requires_parking else "DROP_OFF",
        start_location=drive_segment.endLocation,
        end_location=drive_segment.endLocation,
        start_time=drive_segment.endTime,
        duration_seconds=(
            PARKING_DURATION_SECONDS
            if requires_parking
            else DROP_OFF_ACCESS_BUFFER_SECONDS
        ),
    )


def _merge_walking_group(
    group: list[JourneySegment],
) -> JourneySegment:
    """Combine a group of consecutive compatible walking segments."""

    if len(group) == 1:
        return group[0]

    distance = (
        sum(segment.distanceMeters for segment in group)
        if all(segment.distanceMeters is not None for segment in group)
        else None
    )

    return create_segment(
        kind="WALK",
        start_location=group[0].startLocation,
        end_location=group[-1].endLocation,
        start_time=group[0].startTime,
        duration_seconds=sum(
            segment.durationSeconds for segment in group
        ),
        distance_meters=distance,
        encoded_polyline=merge_polylines([
            segment.encodedPolyline for segment in group
        ]),
    )

# combines any consecutive walking segments
def merge_consecutive_walking_segments(
    segments: list[JourneySegment],
) -> list[JourneySegment]:
    """Merge consecutive walking segments that connect in time and location."""

    merged = []
    walking_group = []

    for segment in segments:

        if segment.kind != "WALK":
            if walking_group:
                merged.append(_merge_walking_group(walking_group))
                walking_group = []

            merged.append(segment)
            continue

        if walking_group and not segments_are_continuous(
            [walking_group[-1], segment]
        ):
            merged.append(_merge_walking_group(walking_group))
            walking_group = []

        walking_group.append(segment)

    if walking_group:
        merged.append(_merge_walking_group(walking_group))

    return merged
