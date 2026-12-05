
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request, status

from app.models.planning import PlanningRequest, PlanningResponse
from app.services.planning_preview import (
    InvalidPreviewScenario,
    PlanningPreviewResponse,
    preview_planning,
)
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
    preview: Literal["scenarios", "journeys"] | None = None,
    scenario: Annotated[int | None, Query(ge=1)] = None,
) -> PlanningResponse | PlanningPreviewResponse:
    if scenario is not None and preview != "journeys":
        raise HTTPException(status_code=422, detail="scenario requires preview=journeys")

    if preview is not None:
        try:
            return await preview_planning(
                request,
                request_id=http_request.state.request_id,
                metrics=http_request.state.metrics,
                include_journeys=preview == "journeys",
                scenario_number=scenario,
            )
        except InvalidPreviewScenario as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except TimeoutError as exc:
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail="Planning preview timed out",
            ) from exc

    return await planJourneyService(
        request, request_id=http_request.state.request_id
    )
