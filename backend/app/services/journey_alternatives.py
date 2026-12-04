import logging
from collections.abc import Iterator
from datetime import datetime, timezone

from pydantic import ValidationError

from app.config import (
    MAX_ACCESS_ROUTE_ALTERNATIVES,
    MAX_CONNECTOR_ROUTE_ALTERNATIVES,
    MAX_TRANSIT_ROUTE_ALTERNATIVES,
    MAX_EGRESS_ROUTE_ALTERNATIVES,
)
from app.models.common import Location
from app.models.journey import Journey, JourneySegment
from app.models.routing import TravelMode
from app.services.exploration_budget import ExplorationBudget
from app.services.route_request_cache import RouteRequestCache
from app.services.journey_composer import (
    compose_access_segments,
    compose_transit_segments,
    compose_post_transit_segments,
    compose_multimodal_journey,
    compose_direct_journey,
)


logger = logging.getLogger(__name__)

MOVEMENT_MODES = {
    TravelMode.DRIVE,
    TravelMode.WALK,
    TravelMode.BICYCLE,
}

# construct a list of all access routes from origin to a
# transit station, each consisting of a list of segments
def enumerate_access_alternatives(
    *,
    origin: Location,
    transit_start: Location,
    departure_time: datetime,
    mode: TravelMode,
    route_cache: RouteRequestCache,
    requires_parking: bool = True,
    parking_location: Location | None = None,
) -> Iterator[list[JourneySegment]]:

    access_target = (
        parking_location
        if parking_location is not None
        else transit_start
    )

    result = route_cache.get_routes(
        origin=origin,
        destination=access_target,
        mode=mode,
        departure_time=(
            departure_time
            if mode == TravelMode.DRIVE
            else None
        ),
    )

    if result is None:
        return

    for route in result.routes[:MAX_ACCESS_ROUTE_ALTERNATIVES]:

        # First attempt access without a walking connector.
        segments = compose_access_segments(
            origin=origin,
            transit_start=transit_start,
            start_time=departure_time,
            mode=mode,
            route=route,
            requires_parking=requires_parking,
            parking_location=parking_location,
        )

        if segments is not None:
            yield segments
            continue

        # Only driving access with parking supports
        # a separate walking connector.
        if mode != TravelMode.DRIVE or not requires_parking:
            continue

        # Validate the driving route before requesting
        # a walking connector.
        drive_journey = compose_direct_journey(
            origin=origin,
            destination=access_target,
            departure_time=departure_time,
            mode=TravelMode.DRIVE,
            route=route,
        )

        if drive_journey is None:
            continue

        connector_result = route_cache.get_routes(
            origin=drive_journey.segments[-1].endLocation,
            destination=transit_start,
            mode=TravelMode.WALK,
        )

        if connector_result is None:
            continue

        for connector in connector_result.routes[
            :MAX_CONNECTOR_ROUTE_ALTERNATIVES
        ]:
            segments = compose_access_segments(
                origin=origin,
                transit_start=transit_start,
                start_time=departure_time,
                mode=mode,
                route=route,
                requires_parking=requires_parking,
                parking_location=parking_location,
                connector_route=connector,
            )

            if segments is not None:
                yield segments
                

# retrieves transit routes (limited to the max budget we
# have set), and calls compose_transit_segments on each,
# skipping infeasible routes
def enumerate_transit_alternatives(
    *,
    origin: Location,
    destination: Location,
    departure_time: datetime,
    route_cache: RouteRequestCache,
) -> Iterator[list[JourneySegment]]:

    result = route_cache.get_routes(
        origin=origin,
        destination=destination,
        mode=TravelMode.TRANSIT,
        departure_time=departure_time,
    )

    if result is None:
        return

    for route in result.routes[:MAX_TRANSIT_ROUTE_ALTERNATIVES]:

        try:
            segments = compose_transit_segments(
                route=route,
                boarding_location=origin,
                destination=destination,
                start_time=departure_time,
            )

        except ValidationError as exc:
            logger.debug(
                "Rejecting invalid transit alternative: %s",
                exc,
            )
            continue

        if segments:
            yield segments
            

# implements the final portion of the journey (ie. from
# final transit station to destination)
def enumerate_egress_alternatives(
    *,
    origin: Location,
    destination: Location,
    departure_time: datetime,
    mode: TravelMode,
    route_cache: RouteRequestCache,
) -> Iterator[list[JourneySegment]]:

    result = route_cache.get_routes(
        origin=origin,
        destination=destination,
        mode=mode,
        departure_time=(
            departure_time
            if mode == TravelMode.DRIVE
            else None
        ),
    )

    if result is None:
        return

    for route in result.routes[:MAX_EGRESS_ROUTE_ALTERNATIVES]:

        segments = compose_post_transit_segments(
            origin=origin,
            destination=destination,
            start_time=departure_time,
            mode=mode,
            route=route,
        )

        if segments is not None:
            yield segments
            

# this replaces compose_journey, by returning a journey List
# as opposed to a single journey
def compose_journey_alternatives(
    *,
    origin: Location,
    destination: Location,
    departure_time: datetime,
    boarding_location: Location,
    access_mode: TravelMode | None = TravelMode.DRIVE,
    requires_parking: bool = True,
    parking_location: Location | None = None,
    alighting_location: Location | None = None,
    egress_mode: TravelMode | None = None,
    route_cache: RouteRequestCache | None = None,
) -> list[Journey]:

    if departure_time.utcoffset() is None:
        raise ValueError(
            "departure_time must be timezone-aware"
        )

    if access_mode is not None and access_mode not in MOVEMENT_MODES:
        raise ValueError("Unsupported access mode")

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

    if route_cache is None:
        route_cache = RouteRequestCache(ExplorationBudget())

    budget = route_cache.budget
    journeys: list[Journey] = []

    if not budget.can_add_journey():
        return journeys

    # 1. Generate access alternatives.
    if access_mode is None:
        access_options = iter([[]])
    else:
        access_options = enumerate_access_alternatives(
            origin=origin,
            transit_start=boarding_location,
            departure_time=departure_time,
            mode=access_mode,
            route_cache=route_cache,
            requires_parking=requires_parking,
            parking_location=parking_location,
        )

    for access_segments in access_options:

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
            route_cache=route_cache,
        )

        for transit_segments in transit_options:

            # 3. Generate optional egress alternatives.
            if egress_mode is None:
                egress_options = iter([[]])
            else:
                egress_options = enumerate_egress_alternatives(
                    origin=transit_segments[-1].endLocation,
                    destination=destination,
                    departure_time=transit_segments[-1].endTime,
                    mode=egress_mode,
                    route_cache=route_cache,
                )

            for egress_segments in egress_options:

                # 4. Assemble the complete journey.
                journey = compose_multimodal_journey(
                    origin=origin,
                    destination=destination,
                    departure_time=departure_time,
                    access_segments=access_segments,
                    transit_segments=transit_segments,
                    post_transit_segments=egress_segments,
                )

                if journey is None:
                    continue

                # 5. Collect feasible journeys.
                if not budget.try_add_journey():
                    return journeys

                journeys.append(journey)

                if not budget.can_add_journey():
                    return journeys

    return journeys
    


