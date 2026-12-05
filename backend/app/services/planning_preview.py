import asyncio
from datetime import datetime, timezone

from pydantic import BaseModel

from app.config import PLANNING_TIMEOUT_SECONDS
from app.core.metrics import RequestMetrics
from app.models.candidates import TransferCandidate
from app.models.journey import Journey
from app.models.planning import PlanningError, PlanningRequest
from app.models.routing import TravelMode
from app.services.google_routes_client import GoogleRoutesAuthenticationError, GoogleRoutesError
from app.services.journey_alternatives import ScenarioDiagnostics
from app.services.journey_results import filter_and_consolidate_journeys
from app.services.planning_service import explore_baseline, explore_plan, explore_transit_scenario
from app.services.route_request_cache import RouteRequestCache
from app.services.scenario_generator import (
    TransitScenario,
    eligible_baseline_modes,
    eligible_movement_modes,
    generate_transit_scenarios,
)
from app.services.transfer_candidates import find_driving_candidates_for_request


class InvalidPreviewScenario(ValueError):
    """The requested scenario number was absent from the generated list."""


class JourneyPreview(BaseModel):
    baselines: dict[TravelMode, list[Journey]]
    scenarioNumber: int | None
    scenarioJourneys: list[Journey]
    scenarioDiagnostics: ScenarioDiagnostics | None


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
    journeyPreview: JourneyPreview | None = None


class ScenarioCounts(BaseModel):
    generated: int
    completed: int
    failed: int
    cancelled: int
    notStarted: int


class FullPlanningPreviewResponse(BaseModel):
    requestId: str
    departureTime: datetime
    rawJourneyCount: int
    rawJourneys: list[Journey]
    processedJourneyIds: list[str]
    processedJourneyCount: int
    constraintRejectedCount: int
    redundantJourneyCount: int
    isPartial: bool
    errors: list[PlanningError]
    googleRequests: int
    scenarioCounts: ScenarioCounts


async def preview_full_planning(
    request: PlanningRequest, *, request_id: str, metrics: RequestMetrics
) -> FullPlanningPreviewResponse:
    """Expose raw journeys and the IDs retained by result processing."""
    result = await explore_plan(request, metrics=metrics)
    processed = filter_and_consolidate_journeys(
        result.journeys, request.constraints, metrics=metrics
    )
    counters = metrics.snapshot()["counters"]
    generated = counters.get("scenarios_generated", 0)
    completed = counters.get("transfer_searches_completed", 0)
    failed = counters.get("transfer_searches_failed", 0)
    cancelled = counters.get("transfer_searches_cancelled", 0)
    return FullPlanningPreviewResponse(
        requestId=request_id,
        departureTime=result.departure_time,
        rawJourneyCount=len(result.journeys),
        rawJourneys=result.journeys,
        processedJourneyIds=[journey.id for journey in processed.journeys],
        processedJourneyCount=len(processed.journeys),
        constraintRejectedCount=processed.constraint_rejected_count,
        redundantJourneyCount=processed.redundant_count,
        isPartial=result.is_partial,
        errors=result.errors,
        googleRequests=counters.get("google_requests", 0),
        scenarioCounts=ScenarioCounts(
            generated=generated,
            completed=completed,
            failed=failed,
            cancelled=cancelled,
            notStarted=generated - completed - failed - cancelled,
        ),
    )


async def _explore_preview_journeys(
    request: PlanningRequest,
    departure_time: datetime,
    baseline_modes: tuple[TravelMode, ...],
    scenarios: list[TransitScenario],
    scenario_number: int | None,
    cache: RouteRequestCache,
    warnings: list[str],
) -> JourneyPreview:
    if scenario_number is not None and not 1 <= scenario_number <= len(scenarios):
        raise InvalidPreviewScenario(
            f"Scenario {scenario_number} is out of range. Generated {len(scenarios)} scenarios."
        )

    searches = [
        (mode, explore_baseline(
            origin=request.origin,
            destination=request.destination,
            departure_time=departure_time,
            mode=mode,
            fetch_routes=cache.get_routes_async,
        ))
        for mode in baseline_modes
    ]
    diagnostics = None
    if scenario_number is not None:
        diagnostics = ScenarioDiagnostics()
        searches.append((None, explore_transit_scenario(
            request,
            scenarios[scenario_number - 1],
            departure_time=departure_time,
            fetch_routes=cache.get_routes_async,
            diagnostics=diagnostics,
        )))

    results = await asyncio.gather(
        *(search for _, search in searches), return_exceptions=True
    )
    baselines: dict[TravelMode, list[Journey]] = {}
    scenario_journeys: list[Journey] = []
    for (mode, _), result in zip(searches, results):
        label = f"{mode.value} baseline" if mode is not None else f"Scenario {scenario_number}"
        if isinstance(result, GoogleRoutesAuthenticationError):
            raise result
        if isinstance(result, TimeoutError):
            warnings.append(f"{label} ran out of time.")
            continue
        if isinstance(result, GoogleRoutesError):
            warnings.append(f"{label} could not complete its routing requests.")
            continue
        if isinstance(result, BaseException):
            raise result
        if mode is None:
            scenario_journeys = result
        else:
            baselines[mode] = result

    return JourneyPreview(
        baselines=baselines, scenarioNumber=scenario_number,
        scenarioJourneys=scenario_journeys, scenarioDiagnostics=diagnostics,
    )


async def preview_planning(
    request: PlanningRequest,
    *,
    request_id: str,
    metrics: RequestMetrics,
    include_journeys: bool = False,
    scenario_number: int | None = None,
) -> PlanningPreviewResponse:
    """Exercise scenario generation and optional journey exploration through the API."""
    deadline = asyncio.get_running_loop().time() + PLANNING_TIMEOUT_SECONDS
    departure_time = request.departureTime or datetime.now(timezone.utc)
    if include_journeys:
        departure_time = departure_time.replace(microsecond=0)
    constraints = request.constraints
    baseline_modes = eligible_baseline_modes(constraints)
    initial_modes = eligible_movement_modes(constraints, initial=True)
    final_modes = eligible_movement_modes(constraints, initial=False)
    initial_candidates: list[TransferCandidate] = []
    final_candidates: list[TransferCandidate] = []
    warnings: list[str] = []

    scenarios: list[TransitScenario] = []
    journey_preview = None
    screen_drive = constraints.transit is not None and (
        TravelMode.DRIVE in initial_modes or TravelMode.DRIVE in final_modes
    )
    if constraints.transit is not None and (
        TravelMode.BICYCLE in initial_modes or TravelMode.BICYCLE in final_modes
    ):
        warnings.append("Bicycle transfer candidate screening is not available in this preview.")

    if screen_drive or include_journeys:
        async with RouteRequestCache.for_planning(deadline=deadline, metrics=metrics) as cache:
            if screen_drive:
                initial, final = await asyncio.gather(
                    find_driving_candidates_for_request(
                        request, end="ACCESS", departure_time=departure_time, route_cache=cache,
                    ),
                    find_driving_candidates_for_request(
                        request, end="EGRESS", departure_time=departure_time, route_cache=cache,
                    ),
                )
                initial_candidates = initial.candidates
                final_candidates = final.candidates
                failed_checks = initial.failed_station_count + final.failed_station_count
                if failed_checks:
                    warnings.append(f"Google Route Matrix could not complete {failed_checks} station checks.")
                scenarios = generate_transit_scenarios(
                    constraints, initial_candidates=initial_candidates, final_candidates=final_candidates
                )

            if include_journeys:
                journey_preview = await _explore_preview_journeys(
                    request, departure_time, baseline_modes, scenarios, scenario_number, cache, warnings
                )

    return PlanningPreviewResponse(
        requestId=request_id,
        departureTime=departure_time,
        baselineModes=baseline_modes,
        initialModes=initial_modes,
        finalModes=final_modes,
        initialCandidates=initial_candidates,
        finalCandidates=final_candidates,
        scenarios=scenarios,
        googleRequests=metrics.snapshot()["counters"].get("google_requests", 0),
        warnings=warnings,
        journeyPreview=journey_preview,
    )
