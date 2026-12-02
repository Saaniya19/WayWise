
from fastapi import APIRouter, Request, status

from app.models.planning import PlanningRequest, PlanningResponse
from app.services.planning_service import planJourney as planJourneyService


router = APIRouter()


@router.post(
    "/plan",
    response_model=PlanningResponse,
    status_code=status.HTTP_200_OK
)
async def planJourney(
    request: PlanningRequest,
    http_request: Request,
) -> PlanningResponse:
    return await planJourneyService(
        request, request_id=http_request.state.request_id
    )
