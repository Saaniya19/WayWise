from datetime import datetime
from itertools import groupby
from uuid import uuid4
from pydantic import ValidationError

from app.config import (
    SEGMENT_CONTINUITY_TOLERANCE_METERS,
)
from app.models.common import Location
from app.models.journey import (
    Journey,
    JourneySegment,
    derive_journey_type,
)

from app.models.routing import Route, TravelMode
from app.services.segment_builder import segments_are_continuous
from app.utils.geometry import locations_within_tolerance
from app.models.diagnostics import record_rejection
from app.services.segment_builder import build_movement_segment, build_parking_or_dropoff_segment, MOVEMENT_MODES, merge_consecutive_walking_segments

import logging

logger = logging.getLogger(__name__)


def build_journey(
    segments: list[JourneySegment],
    departure_time: datetime,
    *,
    rejections: list[str] | None = None,
) -> Journey | None:
    """Assemble a nonempty sequence, or return None if it is disconnected."""
    if not segments:
        raise ValueError("A journey requires at least one segment")

    if len({segment.id for segment in segments}) != len(segments):
        record_rejection("Rejecting journey: duplicate segment IDs before walking merge", rejections)
        return None
    
    if not segments_are_continuous(segments):
        record_rejection("Rejecting journey: discontinuity before walking merge", rejections)
        return None

    merged_segments = merge_consecutive_walking_segments(segments)

    arrival_time = merged_segments[-1].endTime
    transit_count = sum(segment.kind == "TRANSIT" for segment in merged_segments)

    try:
        return Journey(
            id=str(uuid4()),
            journeyType=derive_journey_type(
                segment.kind for segment in merged_segments
            ),
            segments=merged_segments,
            departureTime=departure_time,
            arrivalTime=arrival_time,
            totalDurationSeconds=int(
                (arrival_time - departure_time).total_seconds()
            ),
            transferCount=max(0, transit_count - 1),
        )

    except ValidationError:
        record_rejection(
            "Rejecting journey: invalid journey fields",
            rejections,
        )
    return None

def _zero_length_walk_at_parking(
    route: Route, parking_endpoint: Location, transit_start: Location
) -> bool:
    start, end = route.start_location, route.end_location
    return (
        route.duration_seconds == 0
        and route.distance_meters in (None, 0)
        and start is not None
        and end is not None
        and locations_within_tolerance(start, end, 0)
        and locations_within_tolerance(parking_endpoint, start, SEGMENT_CONTINUITY_TOLERANCE_METERS)
        and locations_within_tolerance(parking_endpoint, transit_start)
        and all(step.mode == TravelMode.WALK for leg in route.legs for step in leg.segments)
    )


def build_access_segments(
    *,
    origin: Location,
    transit_start: Location,
    start_time: datetime,
    mode: TravelMode,
    route: Route,
    requires_parking: bool = True,
    parking_location: Location | None = None,
    rejections: list[str] | None = None,
) -> list[JourneySegment] | None:

    if mode not in MOVEMENT_MODES:
        raise ValueError(f"Unsupported access mode: {mode}")

    if parking_location is not None and (
        mode != TravelMode.DRIVE or not requires_parking
    ):
        raise ValueError("Parking options require DRIVE access with parking")

    access_target = (
        parking_location
        if parking_location is not None
        else transit_start
    )

    segment = build_movement_segment(
        origin=origin,
        destination=access_target,
        start_time=start_time,
        mode=mode,
        route=route,
        rejections=rejections,
    )

    if segment is None:
        return None

    if mode != TravelMode.DRIVE:
        if not locations_within_tolerance(
            segment.endLocation,
            transit_start,
            SEGMENT_CONTINUITY_TOLERANCE_METERS,
        ):
            record_rejection(
                "Rejecting access route: discontinuity at transit start",
                rejections,
            )
            return None

        return [segment]

    activity = build_parking_or_dropoff_segment(
        segment, requires_parking
    )

    return [segment, activity]

def requires_walking_connector(
    access_target: Location,
    access_endpoint: Location,
    transit_start: Location,
) -> bool:

    return not (
        locations_within_tolerance(
            access_target,
            transit_start,
            SEGMENT_CONTINUITY_TOLERANCE_METERS,
        )
        and locations_within_tolerance(
            access_endpoint,
            transit_start,
            SEGMENT_CONTINUITY_TOLERANCE_METERS,
        )
    )

def build_access_connector(
    *,
    access_segments: list[JourneySegment],
    transit_start: Location,
    connector_route: Route,
    rejections: list[str] | None = None,
) -> list[JourneySegment] | None:

    activity = access_segments[-1]

    if _zero_length_walk_at_parking(
        connector_route,
        activity.endLocation,
        transit_start,
    ):
        return access_segments.copy()

    connector = build_movement_segment(
        origin=activity.endLocation,
        destination=transit_start,
        start_time=activity.endTime,
        mode=TravelMode.WALK,
        route=connector_route,
        rejections=rejections,
    )

    if connector is None or not segments_are_continuous(
        [activity, connector]
    ):
        record_rejection(
            "Rejecting drive access: invalid or disconnected walking connector",
            rejections,
        )
        return None

    if not locations_within_tolerance(
        connector.endLocation,
        transit_start,
        SEGMENT_CONTINUITY_TOLERANCE_METERS,
    ):
        record_rejection(
            "Rejecting walking connector: discontinuity at transit start",
            rejections,
        )
        return None

    return [*access_segments, connector]

def build_egress_segments(
    *,
    origin: Location,
    destination: Location,
    start_time: datetime,
    mode: TravelMode,
    route: Route,
    rejections: list[str] | None = None,
) -> list[JourneySegment] | None:
    """Build the final movement portion of a journey after transit.

    Converts a single-mode route into a journey segment and ensures
    that its starting location connects to the end of transit.

    Returns None if the route is invalid or geographically disconnected.
     """
    if mode not in MOVEMENT_MODES:
        raise ValueError(f"Unsupported post-transit mode: {mode}")

    segment = build_movement_segment(
        origin=origin,
        destination=destination,
        start_time=start_time,
        mode=mode,
        route=route,
        rejections=rejections,
    )
    if segment is None:
        return None
    if not locations_within_tolerance(
        origin, segment.startLocation, SEGMENT_CONTINUITY_TOLERANCE_METERS
    ):
        record_rejection("Rejecting post-transit route: discontinuity at start", rejections)
        return None
    return [segment]


def compose_direct_journey(
    *,
    origin: Location,
    destination: Location,
    departure_time: datetime,
    mode: TravelMode,
    route: Route,
    rejections: list[str] | None = None,
) -> Journey | None:
    """Build one non-transit journey from a supplied route."""
    if mode not in MOVEMENT_MODES:
        raise ValueError(f"Unsupported direct journey mode: {mode}")
    segment = build_movement_segment(
        origin=origin, destination=destination, start_time=departure_time,
        mode=mode, route=route, rejections=rejections,
    )
    if segment is None:
        return None

    return build_journey(
        [segment],
        segment.startTime,
        rejections=rejections,
    )


def _valid_access_order(segments: list[JourneySegment]) -> bool:
    """Check that access segments follow a valid movement and activity order.

    Allows empty access, walking, biking, or driving followed by exactly
    one parking or drop-off activity and optional walking.
    """
    kinds = [segment.kind for segment in segments]
    groups = tuple(kind for kind, _ in groupby(kinds))
    if groups in ((), ("WALK",), ("BIKE",)):
        return True
    for activity in ("PARK", "DROP_OFF"):
        if kinds.count(activity) == 1 and groups in (
            ("DRIVE", activity), ("DRIVE", activity, "WALK")
        ):
            return True
    return False


def compose_multimodal_journey(
    *,
    origin: Location,
    destination: Location,
    departure_time: datetime,
    transit_segments: list[JourneySegment],
    access_segments: list[JourneySegment] | None = None,
    post_transit_segments: list[JourneySegment] | None = None,
    rejections: list[str] | None = None,
) -> Journey | None:
    """Assemble one journey from selected access, transit, and final segments."""
    if departure_time.utcoffset() is None:
        raise ValueError("departure_time must be timezone-aware")

    access = access_segments or []
    final = post_transit_segments or []
    transit_kinds = [segment.kind for segment in transit_segments]
    final_kinds = {segment.kind for segment in final}
    if (
        not _valid_access_order(access)
        or "TRANSIT" not in transit_kinds
        or any(kind not in ("WALK", "WAIT", "TRANSIT") for kind in transit_kinds)
        or (final_kinds and final_kinds not in ({"WALK"}, {"DRIVE"}, {"BIKE"}))
        or any(
            kind == "WAIT" and transit_kinds[index + 1:index + 2] != ["TRANSIT"]
            for index, kind in enumerate(transit_kinds)
        )
    ):
        record_rejection("Rejecting journey: invalid portion order or missing transit ride", rejections)
        return None

    segments = [*access, *transit_segments, *final]
    if not (
        locations_within_tolerance(origin, segments[0].startLocation)
        and locations_within_tolerance(destination, segments[-1].endLocation)
    ):
        record_rejection("Rejecting journey: actual endpoint exceeds snapping tolerance", rejections)
        return None
    
    return build_journey(
        segments,
        departure_time,
        rejections=rejections,
    )
