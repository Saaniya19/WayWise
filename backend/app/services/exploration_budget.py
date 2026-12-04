from dataclasses import dataclass, field

from app.config import (
    MAX_JOURNEY_ALTERNATIVES,
    MAX_ROUTE_REQUESTS,
)


@dataclass
class ExplorationBudget:
    max_route_requests: int = MAX_ROUTE_REQUESTS
    max_journeys: int = MAX_JOURNEY_ALTERNATIVES

    route_requests: int = field(default=0, init=False)
    journeys_generated: int = field(default=0, init=False)

    def __post_init__(self):
        if self.max_route_requests < 0 or self.max_journeys < 0:
            raise ValueError("Exploration limits must be non-negative")

    def can_request_route(self) -> bool:
        return self.route_requests < self.max_route_requests

    def can_add_journey(self) -> bool:
        return self.journeys_generated < self.max_journeys

    def try_consume_route_request(self) -> bool:
        if not self.can_request_route():
            return False

        self.route_requests += 1
        return True

    def try_add_journey(self) -> bool:
        if not self.can_add_journey():
            return False

        self.journeys_generated += 1
        return True
