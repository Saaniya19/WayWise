import asyncio
from datetime import datetime, timezone

from pydantic import BaseModel

from app.config import PLANNING_TIMEOUT_SECONDS
from app.core.metrics import RequestMetrics
from app.models.candidates import TransferCandidate
from app.models.journey import Journey
from app.models.planning import PlanningRequest
from app.models.routing import TravelMode
from app.services.google_routes_client import GoogleRoutesAuthenticationError, GoogleRoutesError
from app.services.journey_alternatives import ScenarioDiagnostics, compose_journey_alternatives
from app.services.planning_service import explore_baseline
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
        scenario = scenarios[scenario_number - 1]
        initial = scenario.initial_candidate
        final = scenario.final_candidate
        searches.append((None, compose_journey_alternatives(
            origin=request.origin,
            destination=request.destination,
            departure_time=departure_time,
            fetch_routes=cache.get_routes_async,
            boarding_location=initial.station.location if initial else None,
            access_mode=initial.accessMode if initial else None,
            requires_parking=initial.requiresParking if initial else False,
            parking_location=initial.parkingLocation if initial else None,
            alighting_location=final.station.location if final else None,
            egress_mode=final.accessMode if final else None,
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
