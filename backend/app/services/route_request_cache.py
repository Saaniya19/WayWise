from datetime import datetime, timezone

from app.models.routing import Coordinates, RouteResult, TravelMode
from app.services.exploration_budget import ExplorationBudget
from app.services.google_routes_client import get_routes


RouteRequestKey = tuple[
    float,
    float,
    float,
    float,
    TravelMode,
    datetime | None,
]


class RouteRequestCache:
    """Cache route requests within a single journey planning request."""

    def __init__(self, budget: ExplorationBudget):
        self.budget = budget
        self._cache: dict[RouteRequestKey, RouteResult] = {}

    @staticmethod
    def _make_key(
        origin: Coordinates,
        destination: Coordinates,
        mode: TravelMode,
        departure_time: datetime | None,
    ) -> RouteRequestKey:

        if departure_time is not None:
            if departure_time.utcoffset() is None:
                raise ValueError(
                    "departure_time must be timezone-aware"
                )

            departure_time = departure_time.astimezone(timezone.utc)

        return (
            origin.latitude,
            origin.longitude,
            destination.latitude,
            destination.longitude,
            mode,
            departure_time,
        )

    def get_routes(
        self,
        origin: Coordinates,
        destination: Coordinates,
        mode: TravelMode,
        departure_time: datetime | None = None,
    ) -> RouteResult | None:

        key = self._make_key(
            origin,
            destination,
            mode,
            departure_time,
        )

        # Reuse previously retrieved routes.
        if key in self._cache:
            return self._cache[key]

        # Only consume budget for new route requests.
        if not self.budget.try_consume_route_request():
            return None

        result = get_routes(
            origin=origin,
            destination=destination,
            mode=mode,
            departure_time=departure_time,
        )

        # Cache results even when no routes were found.
        self._cache[key] = result

        return result
