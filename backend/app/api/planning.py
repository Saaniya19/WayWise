
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request, status

from app.models.planning import PlanningRequest, PlanningResponse
from app.services.planning_preview import (
    FullPlanningPreviewResponse,
    InvalidPreviewScenario,
    PlanningPreviewResponse,
    preview_full_planning,
    preview_planning,
)
from app.services.planning_service import planJourney as planJourneyService
from app.services.planning_service import plan_ranked_journeys


router = APIRouter()


@router.post(
    "/plan",
    response_model=PlanningResponse | PlanningPreviewResponse | FullPlanningPreviewResponse,
    status_code=status.HTTP_200_OK
)
async def planJourney(
    request: PlanningRequest,
    http_request: Request,
    preview: Literal["scenarios", "journeys", "full", "final"] | None = None,
    scenario: Annotated[int | None, Query(ge=1)] = None,
) -> PlanningResponse | PlanningPreviewResponse | FullPlanningPreviewResponse:
    if scenario is not None and preview != "journeys":
        raise HTTPException(status_code=422, detail="scenario requires preview=journeys")

    if preview == "final":
        return await plan_ranked_journeys(
            request, request_id=http_request.state.request_id, metrics=http_request.state.metrics
        )

    if preview == "full":
        return await preview_full_planning(
            request, request_id=http_request.state.request_id, metrics=http_request.state.metrics
        )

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
