from collections.abc import Sequence
from dataclasses import dataclass
from itertools import product, zip_longest

from app.models.candidates import CandidateEnd, TransferCandidate
from app.models.planning import TravelConstraints
from app.models.routing import TravelMode

@dataclass(frozen=True)
class TransitScenario:
    """Transfer choices for one transit search.

    A missing candidate leaves that end to Google's ordinary transit routing.
    Each candidate already carries its movement mode.
    """

    initial_candidate: TransferCandidate | None = None
    final_candidate: TransferCandidate | None = None


def _group_candidates(
    candidates: Sequence[TransferCandidate],
    eligible_modes: tuple[TravelMode, ...],
    end: CandidateEnd,
) -> dict[TravelMode | None, list[TransferCandidate | None]]:
    # Ordinary transit handles walking on an unassisted side.
    groups: dict[TravelMode | None, list[TransferCandidate | None]] = {None: [None]}
    seen: set[tuple[TravelMode, str]] = set()
    for candidate in candidates:
        mode = candidate.accessMode
        if candidate.end != end or mode not in eligible_modes or mode == TravelMode.WALK:
            continue

        key = (mode, candidate.station.id)
        if key in seen:
            continue

        seen.add(key)
        groups.setdefault(mode, []).append(candidate)

    return groups


def generate_transit_scenarios(
    constraints: TravelConstraints,
    *,
    initial_candidates: Sequence[TransferCandidate],
    final_candidates: Sequence[TransferCandidate],
) -> list[TransitScenario]:
    """Build transfer-based scenarios in round-robin order by mode pair."""
    if constraints.transit is None:
        return []

    initial_groups = _group_candidates(
        initial_candidates, constraints.access_modes, "ACCESS"
    )
    final_groups = _group_candidates(
        final_candidates, constraints.egress_modes, "EGRESS"
    )

    # Take one candidate pair from each mode pair per round. Skip the all-None
    # pair because ordinary transit is already an eligible baseline.
    mode_pairs = [
        product(initial_group, final_group)
        for initial_mode, initial_group in initial_groups.items()
        for final_mode, final_group in final_groups.items()
        if initial_mode is not None or final_mode is not None
    ]
    return [
        TransitScenario(*pair)
        for round_pairs in zip_longest(*mode_pairs)
        for pair in round_pairs
        if pair is not None
    ]
