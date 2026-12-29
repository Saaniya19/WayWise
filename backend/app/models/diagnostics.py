import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from app.models.routing import TravelMode


logger = logging.getLogger(__name__)

ScenarioLeg = Literal["access", "connector", "transit", "egress"]


@dataclass
class LegDiagnostics:
    leg: ScenarioLeg
    mode: TravelMode
    departureTime: datetime | None
    outcome: str = "started"
    normalizedAlternatives: int | None = None
    normalizationWarnings: int = 0
    evaluatedAlternatives: int = 0
    acceptedAlternatives: int = 0
    rejectionReasons: list[str] = field(default_factory=list)

    def record(
        self,
        accepted: bool,
        reasons: list[str] | None,
    ) -> None:
        self.evaluatedAlternatives += 1

        if accepted:
            self.acceptedAlternatives += 1
        else:
            self.rejectionReasons.extend(
                reasons or ["Alternative could not be composed."]
            )


@dataclass
class ScenarioDiagnostics:
    lookups: list[LegDiagnostics] = field(default_factory=list)
    assemblyRejections: list[str] = field(default_factory=list)


def record_rejection(
    reason: str,
    rejections: list[str] | None,
) -> None:
    logger.debug(reason)

    if rejections is not None:
        rejections.append(reason)