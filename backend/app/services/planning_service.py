
from datetime import datetime, timezone
from uuid import uuid4

from app.models.planning import PlanningRequest, PlanningResponse


async def planJourney(
    request: PlanningRequest,
    *,
    request_id: str | None = None,
) -> PlanningResponse:
    departureTime = datetime.now(timezone.utc)

    return PlanningResponse(
        requestId=request_id if request_id is not None else str(uuid4()),
        departureTime=departureTime,
        journeys=[],
        isPartial=False,
        errors=[]
    )
