
from collections.abc import Iterable
from typing import Literal
from datetime import datetime

from pydantic import BaseModel, Field, model_validator

from app.models.common import Location
from app.config import SEGMENT_CONTINUITY_TOLERANCE_METERS
from app.utils.geometry import locations_within_tolerance

SegmentKind = Literal[
    "DRIVE",
    "WALK",
    "BIKE",
    "TRANSIT",
    "WAIT",
    "PARK",
    "DROP_OFF"
]

class TransitDetails(BaseModel):
    agencyName: str | None
    serviceName: str | None
    routeShortName: str | None
    vehicleType: str | None
    boardingStop: Location
    alightingStop: Location
    headsign: str | None
    stopCount: int | None = Field(default=None, ge=0, strict=True)
    timingBasis: Literal[
        "SCHEDULED",
        "REALTIME",
        "UNKNOWN"
    ]


class JourneySegment(BaseModel):
    id: str
    kind: SegmentKind

    startLocation: Location
    endLocation: Location

    startTime: datetime
    endTime: datetime

    durationSeconds: int = Field(ge=0, strict=True)
    distanceMeters: float | None = Field(
        default=None,
        ge=0,
        allow_inf_nan=False
    )

    encodedPolyline: str | None
    transitDetails: TransitDetails | None

    @model_validator(mode="after")
    def validateSegment(self):
        # Both timestamps must include timezone information
        if (
            self.startTime.utcoffset() is None
            or self.endTime.utcoffset() is None
        ):
            raise ValueError(
                "Segment timestamps must include timezone information"
            )

        # The end cannot occur before the start
        if self.endTime < self.startTime:
            raise ValueError(
                "endTime cannot be earlier than startTime"
            )

        # Duration must agree with the timestamps
        actualDuration = (
            self.endTime - self.startTime
        ).total_seconds()

        if actualDuration != self.durationSeconds:
            raise ValueError(
                "durationSeconds must match the difference "
                "between startTime and endTime"
            )

        # Transit details are only applicable to transit segments
        if self.kind == "TRANSIT":
            if self.transitDetails is None:
                raise ValueError(
                    "TRANSIT segments must include transitDetails"
                )
        elif self.transitDetails is not None:
            raise ValueError(
                "Only TRANSIT segments can include transitDetails"
            )

        # Stationary activities have no movement data.
        if self.kind in ("WAIT", "PARK", "DROP_OFF"):
            if self.distanceMeters is not None:
                raise ValueError(
                    "WAIT, PARK, and DROP_OFF segments must have distanceMeters=None"
                )
            if self.encodedPolyline is not None:
                raise ValueError(
                    "WAIT, PARK, and DROP_OFF segments must have encodedPolyline=None"
                )
            if (
                self.startLocation.latitude != self.endLocation.latitude
                or self.startLocation.longitude != self.endLocation.longitude
            ):
                raise ValueError(
                    "WAIT, PARK, and DROP_OFF segments must have identical coordinates"
                )

        return self


JourneyType = Literal[
    "WALK_ONLY",
    "DRIVE_ONLY",
    "TRANSIT_ONLY",
    "WALK_TRANSIT",
    "DRIVE_WALK",
    "DRIVE_TRANSIT",
    "DRIVE_WALK_TRANSIT",
    "BIKE_ONLY",
    "BIKE_WALK",
    "BIKE_TRANSIT",
    "BIKE_WALK_TRANSIT",
    "DRIVE_BIKE_TRANSIT",
    "DRIVE_BIKE_WALK_TRANSIT",
]


_JOURNEY_TYPES_BY_MOVEMENT: dict[frozenset[SegmentKind], JourneyType] = {
    frozenset({"WALK"}): "WALK_ONLY",
    frozenset({"DRIVE"}): "DRIVE_ONLY",
    frozenset({"BIKE"}): "BIKE_ONLY",
    frozenset({"TRANSIT"}): "TRANSIT_ONLY",
    frozenset({"WALK", "TRANSIT"}): "WALK_TRANSIT",
    frozenset({"DRIVE", "WALK"}): "DRIVE_WALK",
    frozenset({"DRIVE", "TRANSIT"}): "DRIVE_TRANSIT",
    frozenset({"DRIVE", "WALK", "TRANSIT"}): "DRIVE_WALK_TRANSIT",
    frozenset({"BIKE", "WALK"}): "BIKE_WALK",
    frozenset({"BIKE", "TRANSIT"}): "BIKE_TRANSIT",
    frozenset({"BIKE", "WALK", "TRANSIT"}): "BIKE_WALK_TRANSIT",
    frozenset({"DRIVE", "BIKE", "TRANSIT"}): "DRIVE_BIKE_TRANSIT",
    frozenset({"DRIVE", "BIKE", "WALK", "TRANSIT"}): "DRIVE_BIKE_WALK_TRANSIT",
}


def derive_journey_type(segment_kinds: Iterable[SegmentKind]) -> JourneyType:
    """Classify a journey by its movement kinds."""
    movement = frozenset(
        kind for kind in segment_kinds if kind not in ("WAIT", "PARK", "DROP_OFF")
    )
    journey_type = _JOURNEY_TYPES_BY_MOVEMENT.get(movement)
    if journey_type is None:
        kinds = ", ".join(sorted(movement)) or "none"
        raise ValueError(f"Unsupported journey movement kinds: {kinds}")
    return journey_type


class Journey(BaseModel):
    id: str
    journeyType: JourneyType

    segments: list[JourneySegment] = Field(min_length=1)

    departureTime: datetime
    arrivalTime: datetime

    totalDurationSeconds: int = Field(ge=0, strict=True)
    transferCount: int = Field(ge=0, strict=True)


    @model_validator(mode="after")
    def validateJourney(self):
        # All journey timestamps must be timezone-aware.
        if (
            self.departureTime.utcoffset() is None
            or self.arrivalTime.utcoffset() is None
        ):
            raise ValueError("Journey timestamps must include a timezone")

        # Journey boundaries must match the segment boundaries.
        if self.departureTime != self.segments[0].startTime:
            raise ValueError(
                "departureTime must match the first segment's startTime"
            )

        if self.arrivalTime != self.segments[-1].endTime:
            raise ValueError(
                "arrivalTime must match the last segment's endTime"
            )

        # Segments must be continuous and chronologically ordered.
        # Adjacent segments must connect in time and location.
        for previousSegment, currentSegment in zip(
            self.segments,
            self.segments[1:]
        ):
            if previousSegment.endTime != currentSegment.startTime:
                raise ValueError(
                    "Adjacent segments must connect in time"
                )

            if not locations_within_tolerance(
                previousSegment.endLocation,
                currentSegment.startLocation,
                SEGMENT_CONTINUITY_TOLERANCE_METERS,
            ):
                raise ValueError(
                    "Adjacent segments must connect geographically"
                )

            if previousSegment.kind == "WALK" and currentSegment.kind == "WALK":
                raise ValueError(
                    "Consecutive WALK segments must be merged"
                )
            
        # Segment identifiers must be unique within a journey.
        segmentIds = [segment.id for segment in self.segments]

        if len(segmentIds) != len(set(segmentIds)):
            raise ValueError("Segment IDs must be unique")

        # Total duration includes driving, walking, waiting, and parking.
        actualDuration = (
            self.arrivalTime - self.departureTime
        ).total_seconds()

        if actualDuration != self.totalDurationSeconds:
            raise ValueError(
                "totalDurationSeconds must match journey timestamps"
            )

        # Every additional transit ride counts as a transfer.
        transitRideCount = sum(
            segment.kind == "TRANSIT"
            for segment in self.segments
        )
        expectedTransfers = max(0, transitRideCount - 1)

        if self.transferCount != expectedTransfers:
            raise ValueError(
                "transferCount does not match the transit segments"
            )

        expectedType = derive_journey_type(segment.kind for segment in self.segments)
        if self.journeyType != expectedType:
            raise ValueError(
                f"journeyType must be {expectedType}"
            )

        return self

