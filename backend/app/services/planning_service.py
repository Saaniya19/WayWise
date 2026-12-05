import asyncio
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from anyio import create_task_group, move_on_after
from starlette.concurrency import run_in_threadpool

from app.config import PLANNING_TIMEOUT_SECONDS
from app.core.metrics import RequestMetrics
from app.models.candidates import CandidateEnd, TransferCandidate
from app.models.common import Location
from app.models.journey import Journey
from app.models.planning import PlanningError, PlanningRequest, PlanningResponse
from app.models.routing import TravelMode
from app.services.google_routes_client import (
    GoogleRoutesAuthenticationError,
    GoogleRoutesError,
    GoogleRoutesQuotaError,
)
from app.services.journey_alternatives import (
    RouteLookup,
    ScenarioDiagnostics,
    compose_journey_alternatives,
)
from app.services.journey_composer import compose_direct_journey, compose_journey
from app.services.journey_results import process_journey_results
from app.services.route_request_cache import RouteRequestCache
from app.services.scenario_generator import (
    TransitScenario,
    eligible_baseline_modes,
    eligible_movement_modes,
    generate_transit_scenarios,
)
from app.services.transfer_candidates import find_driving_candidates_for_request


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



async def explore_transit_scenario(
    request: PlanningRequest,
    scenario: TransitScenario,
    *,
    departure_time: datetime,
    fetch_routes: RouteLookup,
    diagnostics: ScenarioDiagnostics | None = None,
) -> list[Journey]:
    """Translate the candidate choices into the enumerator's leg arguments."""
    initial = scenario.initial_candidate
    final = scenario.final_candidate
    return await compose_journey_alternatives(
        origin=request.origin,
        destination=request.destination,
        departure_time=departure_time,
        fetch_routes=fetch_routes,
        boarding_location=initial.station.location if initial else None,
        access_mode=initial.accessMode if initial else None,
        requires_parking=initial.requiresParking if initial else False,
        parking_location=initial.parkingLocation if initial else None,
        alighting_location=final.station.location if final else None,
        egress_mode=final.accessMode if final else None,
        diagnostics=diagnostics,
    )


@dataclass
class PlanningSearchResult:
    departure_time: datetime
    journeys: list[Journey]
    errors: list[PlanningError]

    @property
    def is_partial(self) -> bool:
        return bool(self.errors)


async def explore_plan(
    request: PlanningRequest, *, metrics: RequestMetrics
) -> PlanningSearchResult:
    """Run the eligible searches and keep journeys from completed searches."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + PLANNING_TIMEOUT_SECONDS
    departure_time = (request.departureTime or datetime.now(timezone.utc)).replace(microsecond=0)
    result = PlanningSearchResult(departure_time, [], [])
    constraints = request.constraints
    baseline_modes = eligible_baseline_modes(constraints)
    initial_modes = eligible_movement_modes(constraints, initial=True)
    final_modes = eligible_movement_modes(constraints, initial=False)
    candidate_ends: list[CandidateEnd] = []
    fatal_error: GoogleRoutesAuthenticationError | None = None

    def add_error(code: str, message: str) -> None:
        error = PlanningError(code=code, message=message, journeyId=None)
        if error not in result.errors:
            result.errors.append(error)

    def report_timeout() -> None:
        add_error("PLANNING_TIMEOUT", "Some searches did not finish before the planning deadline.")

    if constraints.transit is not None:
        if TravelMode.DRIVE in initial_modes:
            candidate_ends.append("ACCESS")
        if TravelMode.DRIVE in final_modes:
            candidate_ends.append("EGRESS")
        if TravelMode.BICYCLE in initial_modes or TravelMode.BICYCLE in final_modes:
            add_error(
                "BICYCLE_CANDIDATES_UNAVAILABLE",
                "Bicycle transfer candidates could not be screened.",
            )

    with metrics.measure("planning_search"):
        async with RouteRequestCache.for_planning(deadline=deadline, metrics=metrics) as cache:
            def report_routing_failure(
                error: GoogleRoutesError | TimeoutError, code: str, label: str
            ) -> None:
                nonlocal fatal_error
                if isinstance(error, GoogleRoutesAuthenticationError):
                    fatal_error = error
                    searches.cancel_scope.cancel()
                elif isinstance(error, TimeoutError):
                    report_timeout()
                elif isinstance(error, GoogleRoutesQuotaError):
                    add_error("UPSTREAM_QUOTA_EXCEEDED", "Google routing quota was exceeded.")
                else:
                    add_error(code, f"{label} could not complete its routing requests.")

            async def collect_journeys(
                search: Awaitable[list[Journey]], kind: str, label: str
            ) -> None:
                try:
                    journeys = await search
                except asyncio.CancelledError:
                    metrics.increment(f"{kind}_searches_cancelled")
                    raise
                except (GoogleRoutesError, TimeoutError) as error:
                    metrics.increment(f"{kind}_searches_failed")
                    report_routing_failure(error, "SCENARIO_ROUTING_FAILED", label)
                else:
                    result.journeys.extend(journeys)
                    metrics.increment(f"{kind}_searches_completed")
                    metrics.increment("journeys_generated", len(journeys))

            async def schedule_transfer_searches() -> None:
                candidates: dict[CandidateEnd, list[TransferCandidate]] = {
                    "ACCESS": [], "EGRESS": [],
                }

                async def screen(end: CandidateEnd) -> None:
                    label = "Initial" if end == "ACCESS" else "Final"
                    try:
                        screened = await find_driving_candidates_for_request(
                            request, end=end, departure_time=departure_time, route_cache=cache
                        )
                    except (GoogleRoutesError, TimeoutError) as error:
                        report_routing_failure(
                            error, "CANDIDATE_SEARCH_FAILED", f"{label} candidate screening"
                        )
                    else:
                        candidates[end] = screened.candidates
                        metrics.increment("transfer_candidates", len(screened.candidates))
                        if screened.failed_station_count:
                            add_error(
                                "CANDIDATE_SEARCH_FAILED",
                                f"{label} candidate screening could not evaluate "
                                f"{screened.failed_station_count} station checks.",
                            )

                async with create_task_group() as screening:
                    for end in candidate_ends:
                        screening.start_soon(screen, end)

                if fatal_error is not None:
                    return

                scenarios = generate_transit_scenarios(
                    constraints,
                    initial_candidates=candidates["ACCESS"],
                    final_candidates=candidates["EGRESS"],
                )
                metrics.increment("scenarios_generated", len(scenarios))
                for index, scenario in enumerate(scenarios, start=1):
                    if loop.time() >= deadline:
                        report_timeout()
                        break
                    searches.start_soon(
                        collect_journeys,
                        explore_transit_scenario(
                            request, scenario, departure_time=departure_time,
                            fetch_routes=cache.get_routes_async,
                        ),
                        "transfer",
                        f"Transfer scenario {index}",
                    )

            with move_on_after(max(0.0, deadline - loop.time())) as planning_timeout:
                async with create_task_group() as searches:

                    for mode in baseline_modes:
                        searches.start_soon(
                            collect_journeys,
                            explore_baseline(
                                origin=request.origin, destination=request.destination,
                                departure_time=departure_time, mode=mode,
                                fetch_routes=cache.get_routes_async,
                            ),
                            "baseline",
                            f"{mode.value} baseline",
                        )
                    if candidate_ends:
                        searches.start_soon(schedule_transfer_searches)

            if planning_timeout.cancel_called:
                report_timeout()

    if fatal_error is not None:
        metrics.record_outcome("failed")
        raise fatal_error

    metrics.record_outcome("partial" if result.is_partial else "complete")
    return result


async def plan_ranked_journeys(
    request: PlanningRequest, *, request_id: str, metrics: RequestMetrics
) -> PlanningResponse:
    """Return the public journey response from the concurrent search."""
    search = await explore_plan(request, metrics=metrics)
    processed = process_journey_results(search.journeys, request.constraints, metrics=metrics)
    return PlanningResponse(
        requestId=request_id,
        departureTime=search.departure_time,
        journeys=processed.journeys,
        isPartial=search.is_partial,
        errors=search.errors,
    )
