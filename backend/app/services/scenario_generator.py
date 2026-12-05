from app.models.planning import NO_LIMIT, AccessConstraint, TravelConstraints
from app.models.routing import TravelMode


def _allows_movement(constraint: AccessConstraint | None, *, initial: bool) -> bool:
    """Check the limit for this side in the constraint's chosen units.

    AccessConstraint normalizes zero to None. NO_LIMIT still enables the mode.
    """
    if constraint is None:
        return False

    if constraint.limitType == "TIME":
        limit = constraint.maxInitialSeconds if initial else constraint.maxFinalSeconds
    else:
        limit = constraint.maxInitialKm if initial else constraint.maxFinalKm

    return limit == NO_LIMIT or (isinstance(limit, (int, float)) and limit > 0)


def eligible_movement_modes(
    constraints: TravelConstraints, *, initial: bool
) -> tuple[TravelMode, ...]:
    """Return movement modes to explore at the specified end.

    Walking is always explored. The walking limit is checked on completed journeys.
    """
    modes = [TravelMode.WALK]
    if _allows_movement(constraints.driving, initial=initial):
        modes.append(TravelMode.DRIVE)
    if _allows_movement(constraints.biking, initial=initial):
        modes.append(TravelMode.BICYCLE)
    return tuple(modes)


def eligible_baseline_modes(constraints: TravelConstraints) -> tuple[TravelMode, ...]:
    """Return direct movement modes and ordinary transit when enabled.

    A direct drive or bike trip uses the origin-side allowance, matching the
    constraint filter. A transit constraint enables transit even with zero transfers.
    """
    modes = eligible_movement_modes(constraints, initial=True)
    if constraints.transit is not None:
        return (*modes, TravelMode.TRANSIT)
    return modes
