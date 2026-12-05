from datetime import datetime, timedelta, timezone
from itertools import groupby
from haversine import haversine, Unit
from uuid import uuid4
from pydantic import ValidationError

from app.config import (
    DROP_OFF_ACCESS_BUFFER_SECONDS,
    PARKING_DURATION_SECONDS,
    GOOGLE_SNAPPING_TOLERANCE_METERS,
    SEGMENT_CONTINUITY_TOLERANCE_METERS,
)
from app.models.common import Location
from app.models.journey import (
    Journey,
    JourneySegment,
    TransitDetails,
    derive_journey_type,
)
from app.models.routing import Route, Segment, TravelMode
from app.services.google_routes_client import get_routes
from app.services.timing_service import checkConnection
from app.models.journey import SegmentKind

import polyline
import logging

logger = logging.getLogger(__name__)


def _reject(reason: str, rejections: list[str] | None) -> None:
    logger.debug(reason)
    if rejections is not None:
        rejections.append(reason)

def merge_polylines(
    first: str | None,
    second: str | None,
) -> str | None:
    if not first or not second:
        logger.debug(
            "Cannot merge polylines: missing segment geometry"
        )
        return None

    try:
        first_points = polyline.decode(first)
        second_points = polyline.decode(second)
    except (IndexError, OverflowError):
        logger.debug("Cannot merge polylines: malformed segment geometry")
        return None

    # Avoid duplicating the shared endpoint.
    if first_points and second_points:
        if first_points[-1] == second_points[0]:
            second_points = second_points[1:]

    return polyline.encode(first_points + second_points)


# checks whether two locations are within a specified
# distance tolerance (using haversine)
def locations_match(
    first: Location,
    second: Location,
    tolerance_meters: float,
) -> bool:
    distance = haversine(
        (first.latitude, first.longitude),
        (second.latitude, second.longitude),
        unit=Unit.METERS,
    )

    return distance <= tolerance_meters
    

# constructs a journey segment from explicitly provided params
def make_segment(
    kind: SegmentKind,
    start_location: Location,
    end_location: Location,
    start_time: datetime,
    duration_seconds: int,
    distance_meters: float | None = None,
    encoded_polyline: str | None = None,
    transit_details: TransitDetails | None = None,
) -> JourneySegment:

    return JourneySegment(
        id=str(uuid4()),
        kind=kind,
        startLocation=start_location,
        endLocation=end_location,
        startTime=start_time,
        endTime=start_time + timedelta(
            seconds=duration_seconds
        ),
        durationSeconds=duration_seconds,
        distanceMeters=distance_meters,
        encodedPolyline=encoded_polyline,
        transitDetails=transit_details,
    )
    

def _route_endpoints(
    route: Route, origin: Location, destination: Location,
    *,
    rejections: list[str] | None = None,
) -> tuple[Location, Location] | None:
    start, end = route.start_location, route.end_location
    if start is None or end is None:
        _reject("Rejecting route: missing endpoints", rejections)
        return None
    if not (
        locations_match(origin, start, GOOGLE_SNAPPING_TOLERANCE_METERS)
        and locations_match(destination, end, GOOGLE_SNAPPING_TOLERANCE_METERS)
    ):
        _reject("Rejecting route: endpoint exceeds snapping tolerance", rejections)
        return None
    return start, end


# validates an existing route and extracts its params before
# passing them to make_segment()
def make_route_segment(
    route: Route,
    kind: SegmentKind,
    origin: Location,
    destination: Location,
    start_time: datetime,
    *,
    rejections: list[str] | None = None,
) -> JourneySegment | None:

    if (
        route.duration_seconds is None
        or route.duration_seconds < 0
        or route.distance_meters is None
    ):
        _reject("Rejecting movement route: missing or invalid duration or distance", rejections)
        return None

    endpoints = _route_endpoints(route, origin, destination, rejections=rejections)
    if endpoints is None:
        return None
    start, end = endpoints

    return make_segment(
        kind=kind,
        start_location=start,
        end_location=end,
        start_time=start_time,
        duration_seconds=route.duration_seconds,
        distance_meters=route.distance_meters,
        encoded_polyline=route.encoded_polyline,
    )

def compose_walking_step(
    step: Segment,
    current_location: Location,
    current_time: datetime,
    *,
    rejections: list[str] | None = None,
) -> JourneySegment | None:

    if (
        step.duration_seconds is None
        or step.duration_seconds < 0
        or step.distance_meters is None
        or step.distance_meters < 0
        or step.start_location is None
        or step.end_location is None
    ):
        _reject("Rejecting walking step: missing or invalid step data", rejections)
        return None

    if not locations_match(
        current_location,
        step.start_location,
        SEGMENT_CONTINUITY_TOLERANCE_METERS,
    ):
        _reject("Rejecting walking step: geographical discontinuity", rejections)
        return None

    return make_segment(
        kind="WALK",
        start_location=step.start_location,
        end_location=step.end_location,
        start_time=current_time,
        duration_seconds=step.duration_seconds,
        distance_meters=step.distance_meters,
        encoded_polyline=step.encoded_polyline,
    )
    

def compose_transit_step(
    step: Segment,
    current_location: Location,
    current_time: datetime,
    *,
    rejections: list[str] | None = None,
) -> list[JourneySegment] | None:

    segments = []
    details = step.transit_details

    if (
        details is None
        or details.departure_time is None
        or details.arrival_time is None
        or details.departure_stop is None
        or details.arrival_stop is None
        or details.departure_stop.location is None
        or details.arrival_stop.location is None
    ):
        _reject("Rejecting transit step: missing required transit details", rejections)
        return None

    if (
        details.departure_time.utcoffset() is None
        or details.arrival_time.utcoffset() is None
    ):
        _reject("Rejecting transit step: timestamps are not timezone-aware", rejections)
        return None

    if (
        (step.distance_meters is not None and step.distance_meters < 0)
        or (details.stop_count is not None and details.stop_count < 0)
    ):
        _reject("Rejecting transit step: invalid distance or stop count", rejections)
        return None

    departure = details.departure_time.astimezone(
        timezone.utc
    ).replace(microsecond=0)

    arrival = details.arrival_time.astimezone(
        timezone.utc
    ).replace(microsecond=0)

    if arrival <= departure:
        _reject("Rejecting transit step: invalid ride timing", rejections)
        return None

    boarding_stop = details.departure_stop.location
    alighting_stop = details.arrival_stop.location

    if not locations_match(
        current_location,
        boarding_stop,
        SEGMENT_CONTINUITY_TOLERANCE_METERS,
    ):
        _reject("Rejecting transit step: discontinuity at boarding stop", rejections)
        return None

    connection = checkConnection(
        current_time,
        departure,
        minBufferSeconds=0,
    )

    if not connection.isFeasible:
        _reject(
            f"Rejecting transit step: infeasible connection "
            f"(traveller arrival={current_time}, service departure={departure})",
            rejections,
        )
        return None

    wait_seconds = (
        departure - current_time
    ).total_seconds()

    ride_seconds = (
        arrival - departure
    ).total_seconds()

    if wait_seconds > 0:
        segments.append(
            make_segment(
                kind="WAIT",
                start_location=current_location,
                end_location=current_location,
                start_time=current_time,
                duration_seconds=int(wait_seconds),
            )
        )

    transit_details = TransitDetails(
        agencyName=details.agency_name,
        serviceName=details.line_name,
        routeShortName=details.route_short_name,
        vehicleType=details.vehicle_type,
        boardingStop=boarding_stop,
        alightingStop=alighting_stop,
        headsign=details.headsign,
        stopCount=details.stop_count,
        timingBasis="SCHEDULED",
    )

    segments.append(
        make_segment(
            kind="TRANSIT",
            start_location=boarding_stop,
            end_location=alighting_stop,
            start_time=departure,
            duration_seconds=int(ride_seconds),
            distance_meters=step.distance_meters,
            encoded_polyline=step.encoded_polyline,
            transit_details=transit_details,
        )
    )

    return segments


# converts a Google transit route into individual walking,
# waiting, and transit segments, while checking connection
# feasibility and ensuring continuity
def compose_transit_segments(
    route: Route,
    boarding_location: Location,
    destination: Location,
    start_time: datetime,
    *,
    rejections: list[str] | None = None,
) -> list[JourneySegment] | None:

    if start_time.utcoffset() is None:
        raise ValueError("start_time must be timezone-aware")
    endpoints = _route_endpoints(route, boarding_location, destination, rejections=rejections)
    if endpoints is None:
        return None
    _, route_end = endpoints

    segments = []
    current_time = start_time.astimezone(timezone.utc).replace(microsecond=0)
    current_location = boarding_location
    transit_count = 0

    for leg in route.legs:
        for step in leg.segments:

            if step.mode == TravelMode.WALK:
                segment = compose_walking_step(
                    step,
                    current_location,
                    current_time,
                    rejections=rejections,
                )

                if segment is None:
                    return None

                segments.append(segment)

            elif step.mode == TravelMode.TRANSIT:
                transit_segments = compose_transit_step(
                    step,
                    current_location,
                    current_time,
                    rejections=rejections,
                )

                if transit_segments is None:
                    return None

                segments.extend(transit_segments)
                transit_count += 1

            else:
                _reject(f"Rejecting transit route: unsupported step mode {step.mode}", rejections)
                return None

            current_time = segments[-1].endTime
            current_location = segments[-1].endLocation

    if transit_count == 0:
        _reject("Rejecting transit route: no transit segments found", rejections)
        return None

    if not locations_match(
        current_location,
        route_end,
        SEGMENT_CONTINUITY_TOLERANCE_METERS,
    ):
        _reject("Rejecting transit route: final endpoint discontinuity", rejections)
        return None

    if not locations_match(
        current_location, destination, GOOGLE_SNAPPING_TOLERANCE_METERS
    ):
        _reject("Rejecting transit route: actual end exceeds snapping tolerance", rejections)
        return None

    return segments
    

# combines any consecutive walking segments
def merge_walking_segments(
    segments: list[JourneySegment],
) -> list[JourneySegment]:

    merged = []

    for segment in segments:

        if (
            merged
            and merged[-1].kind == "WALK"
            and segment.kind == "WALK"
            and merged[-1].endTime == segment.startTime
            and locations_match(
                merged[-1].endLocation,
                segment.startLocation,
                SEGMENT_CONTINUITY_TOLERANCE_METERS,
            )
        ):
            previous = merged.pop()

            distance = None

            if (
                previous.distanceMeters is not None
                and segment.distanceMeters is not None
            ):
                distance = (
                    previous.distanceMeters
                    + segment.distanceMeters
                )

            merged.append(
                make_segment(
                    kind="WALK",
                    start_location=previous.startLocation,
                    end_location=segment.endLocation,
                    start_time=previous.startTime,
                    duration_seconds=(
                        previous.durationSeconds
                        + segment.durationSeconds
                    ),
                    distance_meters=distance,
                    encoded_polyline=merge_polylines(
                        previous.encodedPolyline,
                        segment.encodedPolyline,
                    ),
                )
            )

        else:
            merged.append(segment)

    return merged


def validate_continuity(segments: list[JourneySegment]) -> bool:
    """Check whether neighboring segments connect in time and location."""
    return all(
        first.endTime == second.startTime
        and locations_match(
            first.endLocation,
            second.startLocation,
            SEGMENT_CONTINUITY_TOLERANCE_METERS,
        )
        for first, second in zip(segments, segments[1:])
    )


def build_journey(
    segments: list[JourneySegment],
    departure_time: datetime,
    *,
    rejections: list[str] | None = None,
) -> Journey | None:
    """Assemble a nonempty sequence, or return None if it is disconnected."""
    if not segments:
        raise ValueError("A journey requires at least one segment")

    # model_copy(update=...) can bypass validation on existing instances.
    for segment in segments:
        if segment.kind in ("WAIT", "PARK", "DROP_OFF"):
            JourneySegment.model_validate(segment.model_dump())

    if not validate_continuity(segments):
        _reject("Rejecting journey: discontinuity before walking merge", rejections)
        return None

    merged_segments = merge_walking_segments(segments)
    if not validate_continuity(merged_segments):
        _reject("Rejecting journey: discontinuity after walking merge", rejections)
        return None

    arrival_time = merged_segments[-1].endTime
    transit_count = sum(segment.kind == "TRANSIT" for segment in merged_segments)

    return Journey(
        id=str(uuid4()),
        journeyType=derive_journey_type(segment.kind for segment in merged_segments),
        segments=merged_segments,
        departureTime=departure_time,
        arrivalTime=arrival_time,
        totalDurationSeconds=int((arrival_time - departure_time).total_seconds()),
        transferCount=max(0, transit_count - 1),
    )


_MOVEMENT_KINDS: dict[TravelMode, SegmentKind] = {
    TravelMode.WALK: "WALK",
    TravelMode.DRIVE: "DRIVE",
    TravelMode.BICYCLE: "BIKE",
}


def _compose_movement_segment(
    *,
    origin: Location,
    destination: Location,
    start_time: datetime,
    mode: TravelMode,
    route: Route,
    time_parameter: str = "start_time",
    rejections: list[str] | None = None,
) -> JourneySegment | None:
    if start_time.utcoffset() is None:
        raise ValueError(f"{time_parameter} must be timezone-aware")

    start_time = start_time.astimezone(timezone.utc).replace(microsecond=0)
    if any(step.mode != mode for leg in route.legs for step in leg.segments):
        _reject("Rejecting movement route: step mode differs from requested mode", rejections)
        return None

    try:
        return make_route_segment(
            route, _MOVEMENT_KINDS[mode], origin, destination, start_time, rejections=rejections
        )
    except ValidationError:
        _reject("Rejecting movement route: invalid segment fields", rejections)
        return None


def _make_drive_access_activity(
    drive_segment: JourneySegment, requires_parking: bool
) -> JourneySegment:
    return make_segment(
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


def _zero_length_walk_at_parking(
    route: Route, parking_endpoint: Location, transit_start: Location
) -> bool:
    start, end = route.start_location, route.end_location
    return (
        route.duration_seconds == 0
        and route.distance_meters in (None, 0)
        and start is not None
        and end is not None
        and locations_match(start, end, 0)
        and locations_match(parking_endpoint, start, SEGMENT_CONTINUITY_TOLERANCE_METERS)
        and locations_match(parking_endpoint, transit_start, GOOGLE_SNAPPING_TOLERANCE_METERS)
        and all(step.mode == TravelMode.WALK for leg in route.legs for step in leg.segments)
    )


def compose_access_segments(
    *,
    origin: Location,
    transit_start: Location,
    start_time: datetime,
    mode: TravelMode,
    route: Route,
    requires_parking: bool = True,
    parking_location: Location | None = None,
    connector_route: Route | None = None,
    rejections: list[str] | None = None,
) -> list[JourneySegment] | None:
    """Build access to transit from one supplied route."""
    if mode not in _MOVEMENT_KINDS:
        raise ValueError(f"Unsupported access mode: {mode}")
    if (parking_location is not None or connector_route is not None) and (
        mode != TravelMode.DRIVE or not requires_parking
    ):
        raise ValueError("Parking options require DRIVE access with parking")

    access_target = parking_location if parking_location is not None else transit_start
    segment = _compose_movement_segment(
        origin=origin, destination=access_target, start_time=start_time,
        mode=mode, route=route, rejections=rejections,
    )
    if segment is None:
        return None
    if mode != TravelMode.DRIVE:
        if not locations_match(
            segment.endLocation, transit_start, SEGMENT_CONTINUITY_TOLERANCE_METERS
        ):
            _reject("Rejecting access route: discontinuity at transit start", rejections)
            return None
        return [segment]

    activity = _make_drive_access_activity(segment, requires_parking)
    if connector_route is None:
        target_within_tolerance = locations_match(
            access_target, transit_start, SEGMENT_CONTINUITY_TOLERANCE_METERS
        )
        if not target_within_tolerance or not locations_match(
            activity.endLocation, transit_start, SEGMENT_CONTINUITY_TOLERANCE_METERS
        ):
            _reject("Rejecting drive access: walking connector required", rejections)
            return None
        return [segment, activity]

    # Google may snap both ends of a short connector to the same point and
    # omit the zero distance. Let transit routing handle any station walk
    # from the actual parking endpoint.
    if _zero_length_walk_at_parking(connector_route, activity.endLocation, transit_start):
        return [segment, activity]

    connector = _compose_movement_segment(
        origin=activity.endLocation,
        destination=transit_start,
        start_time=activity.endTime,
        mode=TravelMode.WALK,
        route=connector_route,
        rejections=rejections,
    )
    if connector is None or not validate_continuity([activity, connector]):
        _reject("Rejecting drive access: invalid or disconnected walking connector", rejections)
        return None
    if not locations_match(
        connector.endLocation, transit_start, SEGMENT_CONTINUITY_TOLERANCE_METERS
    ):
        _reject("Rejecting walking connector: discontinuity at transit start", rejections)
        return None
    return [segment, activity, connector]


def compose_post_transit_segments(
    *,
    origin: Location,
    destination: Location,
    start_time: datetime,
    mode: TravelMode,
    route: Route,
    rejections: list[str] | None = None,
) -> list[JourneySegment] | None:
    """Build one movement segment from the end of the transit portion."""
    if mode not in _MOVEMENT_KINDS:
        raise ValueError(f"Unsupported post-transit mode: {mode}")

    segment = _compose_movement_segment(
        origin=origin,
        destination=destination,
        start_time=start_time,
        mode=mode,
        route=route,
        rejections=rejections,
    )
    if segment is None:
        return None
    if not locations_match(
        origin, segment.startLocation, SEGMENT_CONTINUITY_TOLERANCE_METERS
    ):
        _reject("Rejecting post-transit route: discontinuity at start", rejections)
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
    if mode not in _MOVEMENT_KINDS:
        raise ValueError(f"Unsupported direct journey mode: {mode}")
    segment = _compose_movement_segment(
        origin=origin, destination=destination, start_time=departure_time,
        mode=mode, route=route, time_parameter="departure_time", rejections=rejections,
    )
    if segment is None:
        return None

    try:
        return build_journey([segment], segment.startTime, rejections=rejections)
    except ValidationError:
        _reject("Rejecting direct route: invalid segment or journey fields", rejections)
        return None


def _valid_access_order(segments: list[JourneySegment]) -> bool:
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
    departure_time = departure_time.astimezone(timezone.utc).replace(microsecond=0)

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
        _reject("Rejecting journey: invalid portion order or missing transit ride", rejections)
        return None

    segments = [*access, *transit_segments, *final]
    if not (
        locations_match(origin, segments[0].startLocation, GOOGLE_SNAPPING_TOLERANCE_METERS)
        and locations_match(destination, segments[-1].endLocation, GOOGLE_SNAPPING_TOLERANCE_METERS)
    ):
        _reject("Rejecting journey: actual endpoint exceeds snapping tolerance", rejections)
        return None
    if len({segment.id for segment in segments}) != len(segments):
        _reject("Rejecting journey: duplicate segment IDs before walking merge", rejections)
        return None
    try:
        return build_journey(segments, departure_time, rejections=rejections)
    except ValidationError:
        _reject("Rejecting journey: invalid segment or journey fields", rejections)
        return None


# coordinates driving, parking, drop-off, walking, and transit
# routing calls to construct a feasible multimodal journey
def compose_journey(
    origin: Location,
    destination: Location,
    parking_location: Location | None,
    boarding_location: Location,
    departure_time: datetime,
    requires_parking: bool = True,
) -> Journey | None:

    if departure_time.utcoffset() is None:
        raise ValueError("departure_time must be timezone-aware")

    departure_time = departure_time.astimezone(
        timezone.utc
    ).replace(microsecond=0)

    # Determine driving destination.
    if requires_parking:
        if parking_location is None:
            parking_location = boarding_location

        driving_destination = parking_location
    else:
        driving_destination = boarding_location

    # 1. Request driving routes.
    driving_result = get_routes(
        origin=origin,
        destination=driving_destination,
        mode=TravelMode.DRIVE,
        departure_time=departure_time,
    )

    for driving_route in driving_result.routes:
        drive_segment = make_route_segment(
            route=driving_route,
            kind="DRIVE",
            origin=origin,
            destination=driving_destination,
            start_time=departure_time,
        )

        if drive_segment is None:
            continue

        # 2. Construct parking or drop-off segment.
        stationary_segment = _make_drive_access_activity(drive_segment, requires_parking)

        # 3. Generate walking options.
        walking_options = []

        if requires_parking and not locations_match(
            driving_destination,
            boarding_location,
            SEGMENT_CONTINUITY_TOLERANCE_METERS,
        ):
            walking_result = get_routes(
                origin=stationary_segment.endLocation,
                destination=boarding_location,
                mode=TravelMode.WALK,
            )

            for walking_route in walking_result.routes:
                walk_segment = make_route_segment(
                    route=walking_route,
                    kind="WALK",
                    origin=stationary_segment.endLocation,
                    destination=boarding_location,
                    start_time=stationary_segment.endTime,
                )

                if walk_segment is not None:
                    walking_options.append(walk_segment)

        else:
            # No separate walking segment required.
            walking_options.append(None)

        # 4. Request transit routes for each walking option.
        for walk_segment in walking_options:
            transit_origin = (
                walk_segment.endLocation
                if walk_segment is not None
                else stationary_segment.endLocation
            )
        
            transit_departure_time = (
                walk_segment.endTime
                if walk_segment is not None
                else stationary_segment.endTime
            )

            transit_result = get_routes(
                origin=transit_origin,
                destination=destination,
                mode=TravelMode.TRANSIT,
                departure_time=transit_departure_time,
            )

            for transit_route in transit_result.routes:
                transit_segments = compose_transit_segments(
                    transit_route,
                    transit_origin,
                    destination,
                    transit_departure_time,
                )

                if not transit_segments:
                    continue

                # 5. Assemble the complete journey.
                segments = [drive_segment, stationary_segment]

                if walk_segment is not None:
                    segments.append(walk_segment)

                segments.extend(transit_segments)

                try:
                    journey = build_journey(segments, departure_time)
                except ValidationError as exc:
                    logger.warning(
                        "Rejecting journey due to validation error: %s",
                        exc,
                    )
                    continue
                if journey is not None:
                    return journey

    return None
