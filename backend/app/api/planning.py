
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, status

from app.models.planning import PlanningRequest, PlanningResponse
from app.services.planning_preview import PlanningPreviewResponse, preview_planning
from app.services.planning_service import planJourney as planJourneyService


router = APIRouter()


@router.post(
    "/plan",
    response_model=PlanningResponse | PlanningPreviewResponse,
    status_code=status.HTTP_200_OK
)
async def planJourney(
    request: PlanningRequest,
    http_request: Request,
    preview: Literal["scenarios"] | None = None,
) -> PlanningResponse | PlanningPreviewResponse:
    if preview == "scenarios":
        try:
            return await preview_planning(
                request,
                request_id=http_request.state.request_id,
                metrics=http_request.state.metrics,
            )
        except TimeoutError as exc:
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail="Planning preview timed out",
            ) from exc

    return await planJourneyService(
        request, request_id=http_request.state.request_id
    )
