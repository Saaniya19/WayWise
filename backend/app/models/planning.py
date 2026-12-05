from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator, model_validator, ConfigDict

from app.models.common import Location
from app.models.journey import Journey


# NO_LIMIT ("120+" in the app): replaced by the direct drive to the destination.
NO_LIMIT = "NO_LIMIT"
NoLimit = Literal["NO_LIMIT"]

Kilometres = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Seconds = Annotated[int, Field(ge=0, strict=True)]


class AccessConstraint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limitType: Literal["TIME", "DISTANCE"]

    # Distance limits in kilometres
    maxInitialKm: Kilometres | NoLimit | None = None
    maxFinalKm: Kilometres | NoLimit | None = None

    # Time limits in seconds
    maxInitialSeconds: Seconds | NoLimit | None = None
    maxFinalSeconds: Seconds | NoLimit | None = None

    # None means no driving or biking at that end. 0 is treated as None.
    @field_validator(
        "maxInitialKm", "maxFinalKm", "maxInitialSeconds", "maxFinalSeconds"
    )
    @classmethod
    def zeroToNone(cls, value):
        return None if value == 0 else value

    @model_validator(mode="after")
    def validateLimit(self):
        distanceFields = (
            self.maxInitialKm,
            self.maxFinalKm,
        )

        timeFields = (
            self.maxInitialSeconds,
            self.maxFinalSeconds,
        )

        if self.limitType == "TIME":
            if any(value is not None for value in distanceFields):
                raise ValueError(
                    "TIME constraints cannot specify distance limits"
                )

            if all(value is None for value in timeFields):
                raise ValueError("A time limit is required")

        else:
            if any(value is not None for value in timeFields):
                raise ValueError(
                    "DISTANCE constraints cannot specify time limits"
                )

            if all(value is None for value in distanceFields):
                raise ValueError("A distance limit is required")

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
