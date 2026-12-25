import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timezone

from pydantic import ValidationError

from app.config import (
    MAX_ACCESS_ROUTE_ALTERNATIVES,
    MAX_CONNECTOR_ROUTE_ALTERNATIVES,
    MAX_TRANSIT_ROUTE_ALTERNATIVES,
    MAX_EGRESS_ROUTE_ALTERNATIVES,
    MAX_JOURNEY_ALTERNATIVES,
)
from app.models.common import Location
from app.models.journey import Journey, JourneySegment
from app.models.routing import Coordinates, Route, RouteResult, TravelMode
from app.services.google_routes_client import GoogleRoutesError
from app.services.journey_composer import (
    build_egress_segments,
    compose_multimodal_journey,
    build_access_segments,
    requires_walking_connector,
    build_access_connector,
)
from app.models.diagnostics import (
    ScenarioLeg,
    LegDiagnostics,
    ScenarioDiagnostics,
    record_rejection
)
from app.services.transit_composer import (
    build_segments_from_transit_route,
)

logger = logging.getLogger(__name__)

# A limited lookup may return None when it cannot fetch another route.
RouteLookup = Callable[
    [Coordinates, Coordinates, TravelMode, datetime | None],
    Awaitable[RouteResult | None],
]

async def _fetch_leg(
    fetch_routes: RouteLookup,
    origin: Location,
    destination: Location,
    mode: TravelMode,
    departure_time: datetime | None,
    *,
    leg: ScenarioLeg,
    limit: int | None,
    diagnostics: ScenarioDiagnostics | None,
) -> tuple[list[Route], LegDiagnostics | None]:
    trace = None
    if diagnostics is not None:
        trace = LegDiagnostics(leg=leg, mode=mode, departureTime=departure_time)
        diagnostics.lookups.append(trace)

    try:
        result = await fetch_routes(origin, destination, mode, departure_time)
    except (TimeoutError, GoogleRoutesError) as exc:
        if trace is not None:
            trace.outcome = "timeout" if isinstance(exc, TimeoutError) else "routing_error"
        raise

    if result is None:
        if trace is not None:
            trace.outcome = "lookup_unavailable"
        return [], trace

    if trace is not None:
        trace.outcome = "complete"
        trace.normalizedAlternatives = len(result.routes)
        trace.normalizationWarnings = len(result.warnings)
    return result.routes[:limit], trace


MOVEMENT_MODES = {
    TravelMode.DRIVE,
    TravelMode.WALK,
    TravelMode.BICYCLE,
}

# construct a list of all access routes from origin to a
# transit station, each consisting of a list of segments
async def enumerate_access_alternatives(
    *,
    origin: Location,
    transit_start: Location,
    departure_time: datetime,
    mode: TravelMode,
    fetch_routes: RouteLookup,
    requires_parking: bool = True,
    parking_location: Location | None = None,
    diagnostics: ScenarioDiagnostics | None = None,
) -> AsyncIterator[list[JourneySegment]]:

    access_target = (
        parking_location
        if parking_location is not None
        else transit_start
    )

    routes, access_trace = await _fetch_leg(
        fetch_routes, origin, access_target, mode,
        departure_time if mode == TravelMode.DRIVE else None,
        leg="access", limit=MAX_ACCESS_ROUTE_ALTERNATIVES, diagnostics=diagnostics,
    )

    for route in routes:
        access_rejections = [] if access_trace is not None else None

        segments = build_access_segments(
            origin=origin,
            transit_start=transit_start,
            start_time=departure_time,
            mode=mode,
            route=route,
            requires_parking=requires_parking,
            parking_location=parking_location,
            rejections=access_rejections,
        )

        # Invalid access route.
        if segments is None:
            if access_trace is not None:
                access_trace.record(False, access_rejections)
            continue

        # Determine whether driving access needs a walking connector.
        needs_connector = (
            mode == TravelMode.DRIVE
            and requires_walking_connector(
                access_target,
                segments[-1].endLocation,
                transit_start,
            )
        )

        # Access is already complete.
        if not needs_connector:
            if access_trace is not None:
                access_trace.record(True, None)
            yield segments
            continue

        # Walking connectors are only supported for parking.
        if not requires_parking:
            record_rejection(
                "Rejecting drive access: walking connector required",
                access_rejections,
            )

            if access_trace is not None:
                access_trace.record(False, access_rejections)

            continue

        # Retrieve walking connectors from the existing parking endpoint.
        connectors, connector_trace = await _fetch_leg(
            fetch_routes,
            segments[-1].endLocation,
            transit_start,
            TravelMode.WALK,
            None,
            leg="connector",
            limit=MAX_CONNECTOR_ROUTE_ALTERNATIVES,
            diagnostics=diagnostics,
        )

        connected = False

        for connector in connectors:
            connector_rejections = (
                [] if connector_trace is not None else None
            )

            completed_segments = build_access_connector(
                access_segments=segments,
                transit_start=transit_start,
                connector_route=connector,
                rejections=connector_rejections,
            )

            if connector_trace is not None:
                connector_trace.record(
                    completed_segments is not None,
                    connector_rejections,
                )

            if completed_segments is not None:
                if not connected and access_trace is not None:
                    access_trace.record(True, None)

                connected = True
                yield completed_segments

        if not connected and access_trace is not None:
            access_trace.record(
                False,
                ["Required walking connector could not be constructed."],
            )
                

async def enumerate_transit_alternatives(
    *,
    origin: Location,
    destination: Location,
    departure_time: datetime,
    fetch_routes: RouteLookup,
    diagnostics: ScenarioDiagnostics | None = None,
) -> AsyncIterator[list[JourneySegment]]:

    """Yield up to the transit cap, counting only composed alternatives."""
    routes, trace = await _fetch_leg(
        fetch_routes, origin, destination, TravelMode.TRANSIT, departure_time,
        leg="transit", limit=None, diagnostics=diagnostics,
    )

    accepted = 0
    for route in routes:
        if accepted >= MAX_TRANSIT_ROUTE_ALTERNATIVES:
            break
        rejections = [] if trace is not None else None
        try:
            segments = build_segments_from_transit_route(
                route=route,
                boarding_location=origin,
                destination=destination,
                start_time=departure_time,
                rejections=rejections,
            )

        except ValidationError as exc:
            logger.debug(
                "Rejecting invalid transit alternative: %s",
                exc,
            )
            if trace is not None:
                trace.record(False, ["Rejecting transit alternative: invalid segment fields"])
            continue

        if trace is not None:
            trace.record(bool(segments), rejections)
        if segments:
            accepted += 1
            yield segments
            

# implements the final portion of the journey (ie. from
# final transit station to destination)
async def enumerate_egress_alternatives(
    *,
    origin: Location,
    destination: Location,
    departure_time: datetime,
    mode: TravelMode,
    fetch_routes: RouteLookup,
    diagnostics: ScenarioDiagnostics | None = None,
) -> AsyncIterator[list[JourneySegment]]:

    routes, trace = await _fetch_leg(
        fetch_routes, origin, destination, mode,
        departure_time if mode == TravelMode.DRIVE else None,
        leg="egress", limit=MAX_EGRESS_ROUTE_ALTERNATIVES, diagnostics=diagnostics,
    )

    for route in routes:
        rejections = [] if trace is not None else None
        segments = build_egress_segments(
            origin=origin,
            destination=destination,
            start_time=departure_time,
            mode=mode,
            route=route,
            rejections=rejections,
        )

        if trace is not None:
            trace.record(segments is not None, rejections)
        if segments is not None:
            yield segments
            

async def _without_separate_leg() -> AsyncIterator[list[JourneySegment]]:
    """Yield one empty option so the next leg can still be explored."""
    yield []


async def compose_journey_alternatives(
    *,
    origin: Location,
    destination: Location,
    departure_time: datetime,
    fetch_routes: RouteLookup,
    boarding_location: Location | None = None,
    access_mode: TravelMode | None = None,
    requires_parking: bool = True,
    parking_location: Location | None = None,
    alighting_location: Location | None = None,
    egress_mode: TravelMode | None = None,
    max_journeys: int = MAX_JOURNEY_ALTERNATIVES,
    diagnostics: ScenarioDiagnostics | None = None,
) -> list[Journey]:
    """Explore a single transit scenario in access, transit, then egress order."""
    if max_journeys <= 0:
        raise ValueError("max_journeys must be positive")

    if departure_time.utcoffset() is None:
        raise ValueError(
            "departure_time must be timezone-aware"
        )

    if access_mode is not None and access_mode not in MOVEMENT_MODES:
        raise ValueError("Unsupported access mode")

    if (boarding_location is None) != (access_mode is None):
        raise ValueError(
            "Boarding location and access mode must be specified together"
        )

    if egress_mode is not None and egress_mode not in MOVEMENT_MODES:
        raise ValueError("Unsupported egress mode")

    if parking_location is not None and (
        access_mode != TravelMode.DRIVE
        or not requires_parking
    ):
        raise ValueError(
            "Parking location requires driving access with parking"
        )

    if (alighting_location is None) != (egress_mode is None):
        raise ValueError(
            "Alighting location and egress mode must be specified together"
        )

    departure_time = departure_time.astimezone(
        timezone.utc
    ).replace(microsecond=0)

    journeys: list[Journey] = []

    # 1. Generate access alternatives.
    if access_mode is None or boarding_location is None:
        access_options = _without_separate_leg()
    else:
        access_options = enumerate_access_alternatives(
            origin=origin,
            transit_start=boarding_location,
            departure_time=departure_time,
            mode=access_mode,
            fetch_routes=fetch_routes,
            diagnostics=diagnostics,
            requires_parking=requires_parking,
            parking_location=parking_location,
        )

    async for access_segments in access_options:

        # Use the actual access endpoint and arrival time.
        transit_origin = (
            access_segments[-1].endLocation
            if access_segments
            else origin
        )

        transit_departure_time = (
            access_segments[-1].endTime
            if access_segments
            else departure_time
        )

        transit_destination = (
            alighting_location
            if alighting_location is not None
            else destination
        )

        # 2. Generate transit alternatives.
        transit_options = enumerate_transit_alternatives(
            origin=transit_origin,
            destination=transit_destination,
            departure_time=transit_departure_time,
            fetch_routes=fetch_routes,
            diagnostics=diagnostics,
        )

        async for transit_segments in transit_options:

            # 3. Generate optional egress alternatives.
            if egress_mode is None:
                egress_options = _without_separate_leg()
            else:
                egress_options = enumerate_egress_alternatives(
                    origin=transit_segments[-1].endLocation,
                    destination=destination,
                    departure_time=transit_segments[-1].endTime,
                    mode=egress_mode,
                    fetch_routes=fetch_routes,
                    diagnostics=diagnostics,
                )

            async for egress_segments in egress_options:

                # 4. Assemble the complete journey.
                journey = compose_multimodal_journey(
                    origin=origin,
                    destination=destination,
                    departure_time=departure_time,
                    access_segments=access_segments,
                    transit_segments=transit_segments,
                    post_transit_segments=egress_segments,
                    rejections=diagnostics.assemblyRejections if diagnostics is not None else None,
                )

                if journey is None:
                    continue

                # 5. Collect feasible journeys.
                journeys.append(journey)
                if len(journeys) >= max_journeys:
                    return journeys

    return journeys
