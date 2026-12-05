from datetime import datetime, timedelta, timezone
from uuid import uuid4

from starlette.concurrency import run_in_threadpool

from app.models.common import Location
from app.models.journey import Journey
from app.models.planning import PlanningRequest, PlanningResponse
from app.models.routing import TravelMode
from app.services.journey_alternatives import RouteLookup, compose_journey_alternatives
from app.services.journey_composer import compose_direct_journey, compose_journey


async def planJourney(
    request: PlanningRequest,
    *,
    request_id: str | None = None,
) -> PlanningResponse:

    departureTime = (
        datetime.now(timezone.utc) + timedelta(minutes=5)
    ).replace(microsecond=0)

    # Temporary transfer locations for frontend integration.
    # TODO(SCRUM-69): Replace with dynamic candidate selection.
    parking = Location(
        name="Kitchener GO Parking",
        latitude=43.4550,
        longitude=-80.4790,
    )

    boarding = Location(
        name="Kitchener GO Station",
        latitude=43.4555,
        longitude=-80.4785,
    )

    journey = await run_in_threadpool(
        compose_journey,
        origin=request.origin,
        destination=request.destination,
        parking_location=parking,
        boarding_location=boarding,
        departure_time=departureTime,
    )

    return PlanningResponse(
        requestId=request_id if request_id is not None else str(uuid4()),
        departureTime=departureTime,
        journeys=[journey] if journey is not None else [],
        isPartial=True,
        errors=[]
    )


async def explore_baseline(
    *,
    origin: Location,
    destination: Location,
    departure_time: datetime,
    mode: TravelMode,
    fetch_routes: RouteLookup,
) -> list[Journey]:
    """Explore the supplied eligible mode from origin to destination."""
    if departure_time.utcoffset() is None:
        raise ValueError("departure_time must be timezone-aware")
    departure_time = departure_time.astimezone(timezone.utc).replace(microsecond=0)

    if mode == TravelMode.TRANSIT:
        return await compose_journey_alternatives(
            origin=origin, destination=destination, departure_time=departure_time,
            fetch_routes=fetch_routes,
        )

    result = await fetch_routes(
        origin, destination, mode, departure_time if mode == TravelMode.DRIVE else None
    )
    if result is None:
        return []

    journeys = []
    for route in result.routes:
        journey = compose_direct_journey(
            origin=origin, destination=destination, departure_time=departure_time,
            mode=mode, route=route,
        )
        if journey is not None:
            journeys.append(journey)
    return journeys
