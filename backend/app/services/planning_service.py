from datetime import datetime, timedelta, timezone
from uuid import uuid4

from starlette.concurrency import run_in_threadpool

from app.models.common import Location
from app.models.planning import PlanningRequest, PlanningResponse
from app.services.journey_composer import compose_journey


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