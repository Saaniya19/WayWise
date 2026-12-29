from datetime import datetime, timezone
from app.models.journey import JourneySegment, TransitDetails
from app.services.timing_service import checkConnection

from app.config import SEGMENT_CONTINUITY_TOLERANCE_METERS
from app.models.common import Location
from app.models.routing import Route, Segment, TravelMode
from app.models.diagnostics import record_rejection
from app.utils.geometry import locations_within_tolerance
from app.services.segment_builder import create_segment, validate_route_endpoints


def build_walking_segment_from_step(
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
        record_rejection(
            "Rejecting walking step: missing or invalid step data",
            rejections,
        )
        return None

    if not locations_within_tolerance(
        current_location,
        step.start_location,
        SEGMENT_CONTINUITY_TOLERANCE_METERS,
    ):
        record_rejection(
            "Rejecting walking step: geographical discontinuity",
            rejections,
        )
        return None

    return create_segment(
        kind="WALK",
        start_location=step.start_location,
        end_location=step.end_location,
        start_time=current_time,
        duration_seconds=step.duration_seconds,
        distance_meters=step.distance_meters,
        encoded_polyline=step.encoded_polyline,
    )

def build_wait_and_transit_segments(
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
        record_rejection("Rejecting transit step: missing required transit details", rejections)
        return None

    if (
        details.departure_time.utcoffset() is None
        or details.arrival_time.utcoffset() is None
    ):
        record_rejection("Rejecting transit step: timestamps are not timezone-aware", rejections)
        return None

    if (
        (step.distance_meters is not None and step.distance_meters < 0)
        or (details.stop_count is not None and details.stop_count < 0)
    ):
        record_rejection("Rejecting transit step: invalid distance or stop count", rejections)
        return None

    departure = details.departure_time.astimezone(
        timezone.utc
    ).replace(microsecond=0)

    arrival = details.arrival_time.astimezone(
        timezone.utc
    ).replace(microsecond=0)

    if arrival <= departure:
        record_rejection("Rejecting transit step: invalid ride timing", rejections)
        return None

    boarding_stop = details.departure_stop.location
    alighting_stop = details.arrival_stop.location

    if not locations_within_tolerance(
        current_location,
        boarding_stop,
        SEGMENT_CONTINUITY_TOLERANCE_METERS,
    ):
        record_rejection("Rejecting transit step: discontinuity at boarding stop", rejections)
        return None

    connection = checkConnection(
        current_time,
        departure,
        minBufferSeconds=0,
    )

    if not connection.isFeasible:
        record_rejection(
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
            create_segment(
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
        create_segment(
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


def build_segments_from_transit_route(
    route: Route,
    boarding_location: Location,
    destination: Location,
    start_time: datetime,
    *,
    rejections: list[str] | None = None,
) -> list[JourneySegment] | None:
    """Convert an entire transit route into walking, waiting, and transit segments.

    Processes each route step in sequence, tracking the traveller's current
    location and time to ensure geographical continuity and feasible transit
    connections.

    Returns None if the route is invalid or contains no transit segments.
    """

    if start_time.utcoffset() is None:
        raise ValueError("start_time must be timezone-aware")
    endpoints = validate_route_endpoints(route, boarding_location, destination, rejections=rejections)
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
                segment = build_walking_segment_from_step(
                    step,
                    current_location,
                    current_time,
                    rejections=rejections,
                )

                if segment is None:
                    return None

                segments.append(segment)

            elif step.mode == TravelMode.TRANSIT:
                transit_segments = build_wait_and_transit_segments(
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
                record_rejection(f"Rejecting transit route: unsupported step mode {step.mode}", rejections)
                return None

            current_time = segments[-1].endTime
            current_location = segments[-1].endLocation

    if transit_count == 0:
        record_rejection("Rejecting transit route: no transit segments found", rejections)
        return None

    if not locations_within_tolerance(
        current_location,
        route_end,
        SEGMENT_CONTINUITY_TOLERANCE_METERS,
    ):
        record_rejection("Rejecting transit route: final endpoint discontinuity", rejections)
        return None

    if not locations_within_tolerance(
        current_location, destination
    ):
        record_rejection("Rejecting transit route: actual end exceeds snapping tolerance", rejections)
        return None

    return segments
    
