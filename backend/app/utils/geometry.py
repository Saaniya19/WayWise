from haversine import haversine, Unit

from app.models.common import Location
from app.config import GOOGLE_SNAPPING_TOLERANCE_METERS
import logging
import polyline

logger = logging.getLogger(__name__)


def locations_within_tolerance(
    first: Location,
    second: Location,
    tolerance_meters: float = GOOGLE_SNAPPING_TOLERANCE_METERS,
) -> bool:
    """Check whether two locations are within a specified distance."""

    distance = haversine(
        (first.latitude, first.longitude),
        (second.latitude, second.longitude),
        unit=Unit.METERS,
    )

    return distance <= tolerance_meters

def merge_polylines(
    polylines: list[str | None],
) -> str | None:
    """Combine multiple encoded polylines into a single path.

    Decode each polyline once and avoid duplicating shared endpoints.
    Returns None if any required geometry is missing or malformed.
    """

    if not polylines or any(not p for p in polylines):
        logger.debug("Cannot merge polylines: missing segment geometry")
        return None

    points = []

    try:
        for encoded in polylines:
            decoded = polyline.decode(encoded)

            if points and decoded and points[-1] == decoded[0]:
                decoded = decoded[1:]

            points.extend(decoded)

    except (IndexError, OverflowError):
        logger.debug("Cannot merge polylines: malformed segment geometry")
        return None

    return polyline.encode(points)