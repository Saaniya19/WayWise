from collections.abc import Iterable
from dataclasses import dataclass

from app.core.metrics import RequestMetrics
from app.models.common import Location
from app.models.journey import Journey
from app.models.planning import TravelConstraints
from app.models.routing import TravelMode
from app.services.constraint_filter import checkConstraints
from app.services.journey_ranking import rank_journeys
from app.services.scenario_generator import eligible_movement_modes


@dataclass
class JourneyResults:
    journeys: list[Journey]
    constraint_rejected_count: int
    redundant_count: int


def _coordinates(location: Location) -> tuple[float, float]:
    return location.latitude, location.longitude


def _transit_indices(journey: Journey) -> list[int]:
    return [index for index, segment in enumerate(journey.segments) if segment.kind == "TRANSIT"]


def _uses_only_enabled_modes(
    journey: Journey,
    constraints: TravelConstraints,
    initial_modes: tuple[TravelMode, ...],
    final_modes: tuple[TravelMode, ...],
    transit_indices: list[int],
) -> bool:
    if transit_indices and constraints.transit is None:
        return False

    for index, segment in enumerate(journey.segments):
        if segment.kind == "DRIVE":
            mode = TravelMode.DRIVE
        elif segment.kind == "BIKE":
            mode = TravelMode.BICYCLE
        else:
            continue

        if not transit_indices or index < transit_indices[0]:
            allowed_modes = initial_modes
        elif index > transit_indices[-1]:
            allowed_modes = final_modes
        else:
            return False

        if mode not in allowed_modes:
            return False

    return True


def _equivalent_transit_options(journey: Journey, first_transit: int) -> tuple:
    """Match scheduled rides and vehicle/parking choices across access variants."""
    legs = []
    for index, segment in enumerate(journey.segments):
        if segment.kind in ("WALK", "WAIT"):
            continue

        endpoints = (_coordinates(segment.startLocation), _coordinates(segment.endLocation))
        details = segment.transitDetails
        if details is not None:
            legs.append((
                segment.kind, endpoints, segment.startTime, segment.endTime,
                details.agencyName, details.routeShortName, details.serviceName, details.headsign,
                details.vehicleType, details.timingBasis,
            ))
        elif segment.kind in ("PARK", "DROP_OFF") or (
            segment.kind == "DRIVE" and index < first_transit
        ):
            legs.append((segment.kind, endpoints))
        else:
            # Preserve distinct bike or final-drive routes. The preference is
            # scoped to walking and the initial drive.
            legs.append((
                segment.kind, endpoints, segment.durationSeconds, segment.distanceMeters,
                segment.encodedPolyline,
            ))

    return ("transit", *legs)


def process_journey_results(
    journeys: Iterable[Journey],
    constraints: TravelConstraints,
    *,
    metrics: RequestMetrics,
) -> JourneyResults:
    """Filter completed journeys, consolidate access variants, then rank them."""
    initial_modes = eligible_movement_modes(constraints, initial=True)
    final_modes = eligible_movement_modes(constraints, initial=False)
    kept: list[Journey] = []
    group_slots: dict[tuple, tuple[int, tuple[int, ...]]] = {}
    constraint_rejected_count = 0
    redundant_count = 0

    for journey in journeys:
        transit_indices = _transit_indices(journey)
        constraints_result = checkConstraints(journey, constraints)
        if not constraints_result.isValid or not _uses_only_enabled_modes(
            journey, constraints, initial_modes, final_modes, transit_indices
        ):
            constraint_rejected_count += 1
            continue

        if journey.journeyType == "WALK_ONLY":
            group = ("walk",)
            preference = (journey.totalDurationSeconds,)
        elif transit_indices:
            first_transit = transit_indices[0]
            group = _equivalent_transit_options(journey, first_transit)
            initial_driving = sum(
                segment.durationSeconds for segment in journey.segments[:first_transit]
                if segment.kind == "DRIVE"
            )
            walking = sum(
                segment.durationSeconds for segment in journey.segments if segment.kind == "WALK"
            )
            preference = (initial_driving, walking, journey.totalDurationSeconds)
        else:
            kept.append(journey)
            continue

        previous = group_slots.get(group)
        if previous is None:
            group_slots[group] = (len(kept), preference)
            kept.append(journey)
        else:
            redundant_count += 1
            slot, best = previous
            # Reuse the ranker's stable tie-break when the variants are equally fast.
            if preference < best or (
                preference == best
                and rank_journeys([kept[slot], journey], max_results=1)[0] is journey
            ):
                group_slots[group] = (slot, preference)
                kept[slot] = journey

    ranked = rank_journeys(kept)
    redundant_count += len(kept) - len(ranked)
    metrics.increment("journeys_rejected_by_constraints", constraint_rejected_count)
    metrics.increment("redundant_journeys_removed", redundant_count)
    metrics.increment("journeys_after_filtering", len(ranked))
    return JourneyResults(ranked, constraint_rejected_count, redundant_count)
