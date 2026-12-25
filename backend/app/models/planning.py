from datetime import datetime, timezone
from typing import Literal
from dataclasses import dataclass
import math

from pydantic import BaseModel, Field, field_validator, model_validator, ConfigDict

from app.models.common import Location
from app.models.journey import Journey
from app.models.routing import TravelMode

# NO_LIMIT ("120+" in the app): replaced by the direct drive to the destination.
NO_LIMIT = "NO_LIMIT"
NoLimit = Literal["NO_LIMIT"]

class AccessConstraint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limitType: Literal["TIME", "DISTANCE"]

    # Seconds for TIME, kilometres for DISTANCE.
    initialLimit: float | NoLimit | None = None
    finalLimit: float | NoLimit | None = None

    @property
    def allows_initial(self) -> bool:
        return self.initialLimit is not None

    @property
    def allows_final(self) -> bool:
        return self.finalLimit is not None

    @field_validator("initialLimit", "finalLimit", mode="before")
    @classmethod
    def validate_limit(cls, value, info):
        if value is None or value == NO_LIMIT:
            return value

        if isinstance(value, bool):
            raise ValueError("Limit must be numeric")

        if not isinstance(value, (int, float)):
            raise ValueError("Limit must be numeric")

        if not math.isfinite(value) or value < 0:
            raise ValueError("Limit must be finite and non-negative")

        if info.data.get("limitType") == "TIME":
            if not isinstance(value, int):
                raise ValueError("Time limits must be integer seconds")

        return None if value == 0 else value

    @model_validator(mode="after")
    def validate_enabled_movement(self):
        if not self.allows_initial and not self.allows_final:
            raise ValueError("At least one movement limit is required")

        return self

class DrivingConstraint(AccessConstraint):
    requiresParking: bool = Field(default=True, strict=True)


class BikingConstraint(AccessConstraint):
    pass


class TransitConstraint(BaseModel):
    maxTransfers: int = Field(ge=0, strict=True)


class TravelConstraints(BaseModel):
    maxWalkingSegmentMinutes: float | None = Field(
        default=None, ge=0, allow_inf_nan=False
    )
    biking: BikingConstraint | None = None
    driving: DrivingConstraint | None = None
    transit: TransitConstraint | None = None

    @property
    def access_modes(self) -> tuple[TravelMode, ...]:
        modes = [TravelMode.WALK]

        if self.driving and self.driving.allows_initial:
            modes.append(TravelMode.DRIVE)

        if self.biking and self.biking.allows_initial:
            modes.append(TravelMode.BICYCLE)

        return tuple(modes)

    @property
    def egress_modes(self) -> tuple[TravelMode, ...]:
        modes = [TravelMode.WALK]

        if self.driving and self.driving.allows_final:
            modes.append(TravelMode.DRIVE)

        if self.biking and self.biking.allows_final:
            modes.append(TravelMode.BICYCLE)

        return tuple(modes)

    @property
    def direct_search_modes(self) -> tuple[TravelMode, ...]:
        if self.transit is not None:
            return (*self.access_modes, TravelMode.TRANSIT)

        return self.access_modes


class PlanningRequest(BaseModel):
    origin: Location
    destination: Location
    constraints: TravelConstraints
    departureTime: datetime | None = None

    @field_validator("departureTime")
    @classmethod
    def validateDepartureTime(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None

        if value.utcoffset() is None:
            raise ValueError("departureTime must include timezone information")

        departure = value.astimezone(timezone.utc)
        if departure < datetime.now(timezone.utc):
            raise ValueError("departureTime must not be in the past")

        return departure


class PlanningError(BaseModel):
    code: str
    message: str
    journeyId: str | None

class PlanningResponse(BaseModel):
    requestId: str
    departureTime: datetime
    journeys: list[Journey] = Field(default_factory=list)
    isPartial: bool = False
    errors: list[PlanningError] = Field(default_factory=list)

    @model_validator(mode="after")
    def validateResponse(self):
        if self.departureTime.utcoffset() is None:
            raise ValueError(
                "departureTime must include timezone information"
            )

        journeyIds = [journey.id for journey in self.journeys]

        if len(journeyIds) != len(set(journeyIds)):
            raise ValueError(
                "Journey IDs must be unique within a response"
            )

        return self

@dataclass
class PlanningSearchResult:
    departure_time: datetime
    journeys: list[Journey]
    errors: list[PlanningError]

    @property
    def is_partial(self) -> bool:
        return bool(self.errors)

    def add_error(self, code: str, message: str) -> None:
        error = PlanningError(
            code=code,
            message=message,
            journeyId=None
        )

        if error not in self.errors:
            self.errors.append(error)

    def report_timeout(self) -> None:
        self.add_error(
            "PLANNING_TIMEOUT",
            "Some searches did not finish before the planning deadline."
        )
