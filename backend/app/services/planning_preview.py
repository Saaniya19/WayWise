import asyncio
from datetime import datetime, timezone

from pydantic import BaseModel

from app.config import PLANNING_TIMEOUT_SECONDS
from app.core.metrics import RequestMetrics
from app.models.candidates import TransferCandidate
from app.models.planning import PlanningRequest
from app.models.routing import TravelMode
from app.services.route_request_cache import RouteRequestCache
from app.services.scenario_generator import (
    TransitScenario,
    eligible_baseline_modes,
    eligible_movement_modes,
    generate_transit_scenarios,
)
from app.services.transfer_candidates import (
    find_driving_candidates_async,
    resolve_no_limit_async,
)


class PlanningPreviewResponse(BaseModel):
    requestId: str
    departureTime: datetime
    baselineModes: tuple[TravelMode, ...]
    initialModes: tuple[TravelMode, ...]
    finalModes: tuple[TravelMode, ...]
    initialCandidates: list[TransferCandidate]
    finalCandidates: list[TransferCandidate]
    scenarios: list[TransitScenario]
    googleRequests: int
    warnings: list[str]


async def preview_planning(
    request: PlanningRequest, *, request_id: str, metrics: RequestMetrics
) -> PlanningPreviewResponse:
    """Exercise candidate screening and scenario generation through the API."""
    deadline = asyncio.get_running_loop().time() + PLANNING_TIMEOUT_SECONDS
    departure_time = request.departureTime or datetime.now(timezone.utc)
    constraints = request.constraints
    baseline_modes = eligible_baseline_modes(constraints)
    initial_modes = eligible_movement_modes(constraints, initial=True)
    final_modes = eligible_movement_modes(constraints, initial=False)
    initial_candidates: list[TransferCandidate] = []
    final_candidates: list[TransferCandidate] = []
    warnings: list[str] = []

    if constraints.transit is not None:
        if TravelMode.BICYCLE in initial_modes or TravelMode.BICYCLE in final_modes:
            warnings.append("Bicycle transfer candidate screening is not available in this preview.")

        if TravelMode.DRIVE in initial_modes or TravelMode.DRIVE in final_modes:
            async with RouteRequestCache.for_planning(deadline=deadline, metrics=metrics) as cache:
                screening_constraints = await resolve_no_limit_async(
                    constraints,
                    request.origin,
                    request.destination,
                    departure_time=departure_time,
                    route_cache=cache,
                )
                initial, final = await asyncio.gather(
                    find_driving_candidates_async(
                        request.origin, screening_constraints, end="ACCESS", route_cache=cache,
                    ),
                    find_driving_candidates_async(
                        request.destination, screening_constraints, end="EGRESS", route_cache=cache,
                    ),
                )
                initial_candidates = initial.candidates
                final_candidates = final.candidates
                failed_checks = initial.failed_station_count + final.failed_station_count
                if failed_checks:
                    warnings.append(f"Google Route Matrix could not complete {failed_checks} station checks.")

    return PlanningPreviewResponse(
        requestId=request_id,
        departureTime=departure_time,
        baselineModes=baseline_modes,
        initialModes=initial_modes,
        finalModes=final_modes,
        initialCandidates=initial_candidates,
        finalCandidates=final_candidates,
        scenarios=generate_transit_scenarios(
            constraints, initial_candidates=initial_candidates, final_candidates=final_candidates
        ),
        googleRequests=metrics.snapshot()["counters"].get("google_requests", 0),
        warnings=warnings,
    )
